"""One SSH login per git host per run: the Git light's shared ssh connection.

Every `ls-remote` ask and `GitFetchFirst` fetch over ssh starts its own `ssh`, and each of those
is a public-key login: one signature request to the agent, which Secretive shows as one
notification, up to six at once. A `Session` lets the asks of one Git light run share one login
per host through OpenSSH's connection multiplexing (`ControlMaster`):

- the first ask to a host opens the master and every other ask to that host waits for it, so six
  cold asks do not each find no master and log in themselves (measured: 6 logins without the
  wait, 0 after it);
- later asks to the host reuse the master, with no authentication and no signature request;
- the run closes every master with `ssh -O exit` and deletes its socket folder when it ends,
  after an error too. A stop signal ends the process without that, so each master's pid, read
  off `ssh -O check`, and the socket folder are held for the stop handler, which sends the master
  SIGTERM and deletes the folder; `ControlPersist` is only the backstop for a daemon killed with
  SIGKILL.

Repos the operator unticked *YOLO* for (`GitOverrideRepoHelpers`) never use the master: each of
their asks logs in on its own, as before, and their asks to one host run one at a time, so they
do not reach the agent as simultaneous signature requests.

The socket folder is `mkdtemp` under `/tmp`, never the support directory: a Unix socket path is
limited to 104 bytes, ssh adds a 17-character suffix while it creates the master, and `%C` is 40
characters, which leaves 45 bytes for the folder (measured). Too long and ssh either logs in every
time or refuses the connection, so a folder over the budget turns sharing off and says so.

Nothing here contacts a host on its own: `ssh -G` prints the configuration and connects nowhere,
and `ssh -O` speaks only to the local control socket.
"""

import os
import re
import shutil
import stat
import tempfile
import threading
from typing import Callable, Dict, List, Optional, Sequence, Tuple, TypeVar

import child_usage
import dtcommon
from resolution_model import shell_argument

# The ssh every git call here runs, and the hardened base of the shared one. Batch mode, so a
# missing key fails rather than prompting a daemon nobody is watching.
SSH_PROGRAM = "ssh"
SSH_ARGUMENTS: Tuple[str, ...] = (SSH_PROGRAM, "-oBatchMode=yes")
SSH_COMMAND = " ".join(SSH_ARGUMENTS)

# Where the socket folder goes. Tests point it at a temporary directory of their own.
SOCKET_PARENT = "/tmp"
# `dt.<pid>.<8 random characters>`: the pid says which run made it, so the next run can tell a
# live run's folder from one a crash left behind.
DIRECTORY_PREFIX = "dt."
DIRECTORY_NAME = re.compile(r"^dt\.(\d+)\.[A-Za-z0-9_]{8}$")
# Bytes the socket folder may take: 104 for the socket path, minus ssh's 17-character temporary
# suffix, the `/` and the 40 characters of `%C`, measured 2026-12-14 against a loopback sshd.
DIRECTORY_BUDGET = 45
# Idle seconds after the last client before a master closes itself. It is not a limit on the run:
# a master in use stays open however long the run takes. The run closes it with `-O exit`; this
# covers only a daemon killed before it could.
CONTROL_PERSIST_SECONDS = 60
# `ssh -G` and `ssh -O` are local, so anything near this is a hung ssh, not a slow network.
LOCAL_SSH_TIMEOUT = 10
# `ssh -O check`'s answer for a live master, on stderr (OpenSSH mux.c), and the name the master
# runs under, which the stop handler checks before its SIGTERM.
MASTER_PID = re.compile(r"Master running \(pid=(\d+)\)")
MASTER_NAME = "ssh"

# The class a host is reported under, so the log line never names a self-hosted server.
PUBLIC_FORGES = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org")
SELF_HOSTED = "self-hosted"
# The class of an ask whose host `ssh -G` could not name.
UNRESOLVED = "unresolved"

# Why an ask did not share a master, each counted on the `ssh:` line.
FELL_BACK_PATH = "path too long"
FELL_BACK_FOLDER = "folder not created"
FELL_BACK_UNRESOLVED = "host not resolved"
FELL_BACK_NO_MASTER = "no master after first contact"
FELL_BACK_GONE = "master gone"

SSH_URL = re.compile(
    r"^(?:ssh|git\+ssh|ssh\+git)://(?:(?P<user>[^@/]*)@)?(?P<host>\[[^\]/]*\]|[^:/]*)"
    r"(?::(?P<port>\d*))?(?:/|$)",
    re.IGNORECASE,
)
SCP_URL = re.compile(r"^(?:(?P<user>[^@/:]*)@)?(?P<host>\[[^\]/]*\]|[^:/]+):")

# (port, destination): what git hands ssh for a URL, `-p <port>` when the URL has one.
Destination = Tuple[str, str]
# (hostname, port, user, proxyjump) after the ssh config is applied: what `%C` hashes besides the
# local host name, so two aliases of one server share a master and one name for two does not.
HostKey = Tuple[str, str, str, str]
Runner = Callable[..., Tuple[int, str, str]]
Result = TypeVar("Result")


def ssh_destination(url: str) -> Optional[Destination]:
    """The port and `[user@]host` git passes ssh for an ssh URL, or None when it cannot be read.

    A host or user reading as an option is refused, as git refuses it, rather than handed on.
    """
    found = SSH_URL.match(url) or SCP_URL.match(url)
    if not found:
        return None
    host = found.group("host").strip("[]")
    user = found.group("user") or ""
    port = found.groupdict().get("port") or ""
    if not host or host.startswith("-") or user.startswith("-"):
        return None
    return port, "{}@{}".format(user, host) if user else host


def destination_arguments(destination: Destination) -> List[str]:
    """`[-p port] -- destination`: `--` so nothing off a repository's config is an option."""
    port, target = destination
    return (["-p", port] if port else []) + ["--", target]


def host_class(hostname: str) -> str:
    """A public forge's own name, or `self-hosted`, which is all the log says about a host."""
    lowered = hostname.lower()
    for forge in PUBLIC_FORGES:
        if lowered == forge or lowered.endswith("." + forge):
            return forge
    return SELF_HOSTED


def remove_stale_directories(parent: str) -> int:
    """Delete the socket folders a crashed run left in `parent`, returning how many.

    Only a real directory (not a link) owned by this user, named exactly as `Session` names one,
    whose run is no longer alive. A live run's folder is kept, so two runs never delete each
    other's; a pid reused since keeps a dead run's folder until a later run, which costs nothing.
    """
    try:
        names = os.listdir(parent)
    except OSError:
        return 0
    removed = 0
    for name in names:
        matched = DIRECTORY_NAME.match(name)
        if not matched or process_alive(int(matched.group(1))):
            continue
        path = os.path.join(parent, name)
        try:
            details = os.lstat(path)
        except OSError:
            continue
        if not stat.S_ISDIR(details.st_mode) or details.st_uid != os.getuid():
            continue
        shutil.rmtree(path, ignore_errors=True)
        removed += 0 if os.path.lexists(path) else 1
    return removed


def process_alive(pid: int) -> bool:
    """Whether `pid` names a running process; one belonging to somebody else counts as alive."""
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class HostState:
    """One host's master: whether its first ask has been made, and whether a master answered."""

    def __init__(self, destination: Destination, hostname: str) -> None:
        self.lock = threading.Lock()
        self.destination = destination
        self.host_class = host_class(hostname)
        self.contacted = False
        self.live = False
        # The master's pid, from `ssh -O check`, held for the stop handler while it is live.
        self.master_pid = 0


class Session:
    """One Git light run's ssh asks. Every method may be called from any worker thread.

    `enabled` is `GitSSHMultiplex`. Off, a multiplexed ask is an ordinary one, counted as such;
    YOLO-unticked repos are asked one at a time per host either way. Nothing is created until the
    first ask over ssh, so a run with none touches no folder.
    """

    def __init__(self, enabled: bool, parent: str = "", runner: Optional[Runner] = None) -> None:
        self.enabled = enabled
        self.parent = parent or SOCKET_PARENT
        self.runner = runner
        self.lock = threading.Lock()
        self.attempted = False
        self.directory = ""
        self.unavailable = ""
        self.hosts: Dict[HostKey, HostState] = {}
        self.resolved: Dict[Destination, Optional[HostKey]] = {}
        self.own_login_locks: Dict[Optional[HostKey], threading.Lock] = {}
        # Per host class: hosts, opened, reused, fell_back.
        self.tally: Dict[str, Dict[str, int]] = {}
        self.fell_back: Dict[str, int] = {}
        self.own_login_asks = 0
        self.unshared_asks = 0
        self.stale_removed = 0
        self.closed = 0

    def run_ssh(self, arguments: Sequence[str]) -> Tuple[int, str, str]:
        runner = self.runner or dtcommon.run
        return runner([SSH_PROGRAM] + list(arguments), timeout=LOCAL_SSH_TIMEOUT)

    def control_path(self) -> str:
        return os.path.join(self.directory, "%C")

    def shared_command(self) -> str:
        """The ssh command git runs for a shared ask, each argument quoted for git's shell."""
        options = list(SSH_ARGUMENTS) + [
            "-oControlMaster=auto",
            "-oControlPath=" + self.control_path(),
            "-oControlPersist={}".format(CONTROL_PERSIST_SECONDS),
        ]
        return " ".join(shell_argument(option) for option in options)

    def ask(self, url: str, own_login: bool, call: Callable[[str], Result]) -> Result:
        """`call(ssh command)` for one ask over ssh to `url`, shared or not as the rules say.

        `own_login` is a repo in `GitOverrideRepoHelpers`: the plain command, never the master,
        and never at the same time as another such repo's ask to the same host.
        """
        destination = ssh_destination(url)
        key = self.host_key(destination) if destination else None
        if own_login:
            with self.lock:
                self.own_login_asks += 1
                serial = self.own_login_locks.setdefault(key, threading.Lock())
            with serial:
                return call(SSH_COMMAND)
        if not self.enabled:
            with self.lock:
                self.unshared_asks += 1
            return call(SSH_COMMAND)
        klass = host_class(key[0]) if key else UNRESOLVED
        if not self.ensure_directory():
            self.count(klass, "", self.unavailable)
            return call(SSH_COMMAND)
        if key is None or destination is None:
            self.count(klass, "", FELL_BACK_UNRESOLVED)
            return call(SSH_COMMAND)
        with self.lock:
            state = self.hosts.setdefault(key, HostState(destination, key[0]))
        command = self.shared_command()
        with state.lock:
            if not state.contacted:
                # The first ask opens the master; the host's other asks wait on this lock.
                result = call(command)
                state.contacted = True
                state.live = self.master_live(state)
                self.count(state.host_class, "opened" if state.live else "", FELL_BACK_NO_MASTER)
                if state.live:
                    with self.lock:
                        self.tally[state.host_class]["hosts"] += 1
                return result
        if state.live and self.master_live(state):
            self.count(state.host_class, "reused", "")
            return call(command)
        self.count(state.host_class, "", FELL_BACK_GONE)
        result = call(command)
        # `auto` makes this ask the new master when the old one is gone, measured.
        state.live = self.master_live(state)
        return result

    def count(self, klass: str, outcome: str, reason: str) -> None:
        with self.lock:
            counts = self.tally.setdefault(
                klass, {"hosts": 0, "opened": 0, "reused": 0, "fell_back": 0}
            )
            if outcome:
                counts[outcome] += 1
                return
            counts["fell_back"] += 1
            self.fell_back[reason] = self.fell_back.get(reason, 0) + 1

    def host_key(self, destination: Destination) -> Optional[HostKey]:
        """`ssh -G`'s hostname, port, user and proxyjump, cached per destination for the run."""
        with self.lock:
            if destination in self.resolved:
                return self.resolved[destination]
        code, stdout, _ = self.run_ssh(["-G"] + destination_arguments(destination))
        fields: Dict[str, str] = {}
        # Each `name value` line of the printed configuration; nothing when ssh -G failed.
        for line in stdout.splitlines() if code == 0 else []:
            name, _, value = line.partition(" ")
            fields[name.lower()] = value.strip()
        key: Optional[HostKey] = (
            (
                fields["hostname"],
                fields.get("port", ""),
                fields.get("user", ""),
                fields.get("proxyjump", ""),
            )
            if fields.get("hostname")
            else None
        )
        with self.lock:
            self.resolved[destination] = key
        return key

    def master_live(self, state: HostState) -> bool:
        """Whether the host's master answers `-O check`, holding its pid for the stop handler.

        The master `daemon()`izes into a session of its own, out of every recorded child group,
        and the stop handler ends the process without running `close`: without its pid, a master
        outlived a stopped run, open to any process of this user, until `ControlPersist` ran out.
        """
        code, _, stderr = self.run_ssh(
            ["-oControlPath=" + self.control_path(), "-O", "check"]
            + destination_arguments(state.destination)
        )
        found = MASTER_PID.search(stderr) if code == 0 else None
        pid = int(found.group(1)) if found else 0
        if pid != state.master_pid:
            child_usage.release_process(state.master_pid)
            if pid:
                child_usage.hold_process(pid, MASTER_NAME)
            state.master_pid = pid
        return code == 0

    def ensure_directory(self) -> str:
        """The run's socket folder, made at the first shared ask, or "" with the reason set."""
        with self.lock:
            if self.attempted:
                return self.directory
            self.attempted = True
            self.stale_removed = remove_stale_directories(self.parent)
            try:
                directory = tempfile.mkdtemp(
                    prefix="{}{}.".format(DIRECTORY_PREFIX, os.getpid()), dir=self.parent
                )
            except OSError as error:
                self.unavailable = FELL_BACK_FOLDER
                dtcommon.log("git: ssh: shared login off for this run: {}".format(error))
                return ""
            size = len(directory.encode("utf-8"))
            if size > DIRECTORY_BUDGET:
                os.rmdir(directory)
                self.unavailable = FELL_BACK_PATH
                dtcommon.log(
                    "git: ssh: shared login off for this run: {} is {} bytes, over the {}-byte "
                    "budget a socket path leaves it".format(directory, size, DIRECTORY_BUDGET)
                )
                return ""
            self.directory = directory
            # Removed by the stop handler too, after it stops the masters (`master_live`).
            child_usage.hold_temporary(directory)
            return directory

    def close(self) -> None:
        """`ssh -O exit` for every host this run contacted, then delete the socket folder.

        Safe to call more than once and after a failure anywhere: a host with no master answers
        `-O exit` with an error, which is ignored, since ssh -O connects to no host.
        """
        with self.lock:
            directory = self.directory
            # A list comprehension: the hosts whose first ask was made, which may have a master.
            states = [state for state in self.hosts.values() if state.contacted]
            self.directory = ""
        if not directory:
            return
        for state in states:
            code, _, _ = self.run_ssh(
                ["-oControlPath=" + os.path.join(directory, "%C"), "-O", "exit"]
                + destination_arguments(state.destination)
            )
            self.closed += 1 if code == 0 else 0
            child_usage.release_process(state.master_pid)
            state.master_pid = 0
        shutil.rmtree(directory, ignore_errors=True)
        child_usage.release_temporary(directory)

    def summary(self) -> str:
        """The `ssh:` stage line: counts per host class, never a host name."""
        parts: List[str] = []
        for klass in sorted(self.tally):
            counts = self.tally[klass]
            parts.append(
                "{}: {}, {} opened, {} reused, {} fell back".format(
                    klass,
                    dtcommon.counted(counts["hosts"], "host"),
                    dtcommon.counted(counts["opened"], "login"),
                    dtcommon.counted(counts["reused"], "ask"),
                    counts["fell_back"],
                )
            )
        if self.fell_back:
            parts.append(
                "fell back: "
                + ", ".join(
                    "{} {}".format(count, reason)
                    for reason, count in sorted(self.fell_back.items())
                )
            )
        if self.unshared_asks:
            parts.append(
                "shared login off (GitSSHMultiplex): {} on its own login".format(
                    dtcommon.counted(self.unshared_asks, "ask")
                )
            )
        if self.own_login_asks:
            parts.append(
                "YOLO unticked: {} on its own login, one at a time per host".format(
                    dtcommon.counted(self.own_login_asks, "ask")
                )
            )
        if self.attempted:
            parts.append(
                "{} closed, {} left by an earlier run removed".format(
                    dtcommon.counted(self.closed, "master"),
                    dtcommon.counted(self.stale_removed, "socket folder"),
                )
            )
        return "; ".join(parts) or "no asks over ssh"
