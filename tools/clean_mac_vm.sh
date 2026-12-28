#!/bin/bash
# The maintainer's clean-Mac test VMs, on Tart: a base made once per macOS release from Apple's
# IPSW, a clone of it per test, a release installed in a clone, and the updater's timeline read
# back out of it. Everything inside a VM runs over SSH, because a VM made from an IPSW has no Tart
# Guest Agent. docs/build-and-delivery.md, "Clean-Mac test VMs", has the control flow and the exit codes.
#
#   tools/clean_mac_vm.sh base [path/to/UniversalMac_<version>_<build>_Restore.ipsw]
#   tools/clean_mac_vm.sh new downtimer-test-1
#   tools/clean_mac_vm.sh install downtimer-test-1 [https://…/Downtimer-<version>-<build>.zip]
#   tools/clean_mac_vm.sh timeline downtimer-test-1
#   tools/clean_mac_vm.sh ssh downtimer-test-1 'log show --last 5m'
#   tools/clean_mac_vm.sh shot downtimer-test-1 /tmp/first-open.png
set -euo pipefail

usage() {
    cat <<'USAGE'
usage: tools/clean_mac_vm.sh base [IPSW] | new <name> | install <name> [zip URL] | timeline <name>
                           | ssh <name> [command...] | shot <name> <file.png> | --help

  base       make the base VM macos-<version>-<build> from an IPSW (default: the newest
             UniversalMac_<version>_<build>_Restore.ipsw in VM_IPSW_DIR) with tart create
             --from-ipsw, after checking free space; start it, with the admin account, automatic
             login and Remote Login provisioned on a macOS 27 or later guest (an older guest
             prints the Setup Assistant checklist and waits for Return); install your SSH key,
             passwordless sudo, sleep and screen saver off, English (US), a U.S. keyboard and this
             Mac's time zone, point its DNS at this Mac's resolvers, check that Gatekeeper is on
             and accepts the newest published build, and shut it down. Run again on an existing
             base, it skips the creation and repeats the setup.
  new        clone the newest base (or VM_BASE) to <name>, start it, wait for SSH, print the ssh
             command
  install    start <name> when it is not running and wait for SSH, download a build's zip in it,
             unpack it into /Applications, print Gatekeeper's verdict and open it; the zip is
             the one releases/latest.json names unless a URL is given, such as the first
             nightly's:
             https://upd8s.downtimer.jp.net/Downtimer-0.1.0-20261224.0757.zip
  timeline   print the updater's log lines, update.log, bootstrap.log, the update folder and
             the installed build from <name>, and how long the last restart to an update took
  ssh        log in to the running <name> with the script's key, installing it with the password
             when it is refused, and run the command, or a login shell when none is given; exits
             with the command's own status
  shot       capture the running <name>'s window, never the whole screen, into a PNG at twice
             the window's size; the VM needs its window (started without --no-graphics) and the
             terminal app needs Screen Recording permission

Settings, from the environment:
  VM_IPSW_DIR     where base looks for IPSWs (default: AutoPkg's cache folder of
                  com.github.autopkg.arubdesu-recipes.appleipsw.download, its downloads folder)
  VM_DISK_GB      the base's disk size in GB, tart create --disk-size (default: 50, Tart's own)
  VM_MIN_FREE_GB  the free space, in GB, base needs before tart create (default: VM_DISK_GB)
  VM_BASE         the base new clones (default: the newest macos-<version>-<build> in tart list)
  VM_USER         the VM's login (default: admin)
  VM_PASSWORD     its password, 14 characters or more, used by base and to install the key
                  (default: downtimer-test-vm)
  VM_DNS          DNS servers for the VM, space-separated (default: this Mac's resolver #1
                  from scutil --dns)
  VM_TIME_ZONE    the base's time zone (default: this Mac's, from /etc/localtime)
  VM_STATE_DIR    where the script's own key pair (vm_ed25519), each VM's known_hosts file and
                  the run's scratch folder go (default: $TMPDIR/downtimer-clean-mac-vm); no ssh
                  call offers your own keys or asks your agent, and ~/.ssh is never written
  UPDATE_HOST     the update host (default: upd8s.downtimer.jp.net)
  VM_LOG_HOURS    how far back timeline reads the unified log (default: 6)
  VM_WAIT_TRIES   how many times a wait asks before it stops (default: 90)
  VM_POLL_SECONDS the pause between those asks (default: 2)
  VM_START_RETRY_SECONDS
                  the pause before tart run is tried once more after a Virtualization
                  framework (VZErrorDomain) failure (default: 5)
  VM_PYTHON       the Python with PyObjC's Quartz that shot finds the window with (default:
                  /usr/local/bin/managed_python3, MacAdmins Python)
USAGE
}

# Fatal exits, ascending in the order the script's text first reaches them. 64 (sysexits'
# EX_USAGE) is outside the ladder because nothing has been attempted. tests/test_clean_mac_vm.py
# holds these contiguous and docs/build-and-delivery.md's table equal to them.
EXIT_TOOLS=1
EXIT_STATE_DIR=2
EXIT_KEYGEN=3
EXIT_NO_IPSW=4
EXIT_LOW_SPACE=5
EXIT_CREATE=6
EXIT_NO_VM=7
EXIT_VM_EXISTS=8
EXIT_CLONE=9
EXIT_START=10
EXIT_NOT_CONFIRMED=11
EXIT_NO_IP=12
EXIT_NO_SSH_PORT=13
EXIT_KEY_INSTALL=14
EXIT_KEY_LOGIN=15
EXIT_SUDO=16
EXIT_SETTINGS=17
EXIT_DNS_SET=18
EXIT_GATEKEEPER_OFF=19
EXIT_DNS_CHECK=20
EXIT_LATEST=21
EXIT_DOWNLOAD=22
EXIT_NOT_ACCEPTED=23
EXIT_NOT_STOPPED=24
EXIT_NOT_RUNNING=25
EXIT_OPEN=26
EXIT_LOG=27
EXIT_NO_PYTHON=28
EXIT_NO_WINDOW=29
EXIT_CAPTURE=30
EXIT_USAGE=64

VM_IPSW_DIR="${VM_IPSW_DIR:-${HOME}/Library/AutoPkg/Cache/com.github.autopkg.arubdesu-recipes.appleipsw.download/downloads}"
VM_DISK_GB="${VM_DISK_GB:-50}"
VM_MIN_FREE_GB="${VM_MIN_FREE_GB:-${VM_DISK_GB}}"
VM_BASE="${VM_BASE:-}"
VM_USER="${VM_USER:-admin}"
VM_PASSWORD="${VM_PASSWORD:-downtimer-test-vm}"
VM_STATE_DIR="${VM_STATE_DIR:-${TMPDIR:-/tmp}/downtimer-clean-mac-vm}"
# The script's own key pair for test VMs, never the maintainer's, so no agent is asked.
SSH_PRIVATE_KEY="${VM_STATE_DIR}/vm_ed25519"
SSH_PUBLIC_KEY="${SSH_PRIVATE_KEY}.pub"
UPDATE_HOST="${UPDATE_HOST:-upd8s.downtimer.jp.net}"
VM_LOG_HOURS="${VM_LOG_HOURS:-6}"
VM_WAIT_TRIES="${VM_WAIT_TRIES:-90}"
VM_POLL_SECONDS="${VM_POLL_SECONDS:-2}"
VM_START_RETRY_SECONDS="${VM_START_RETRY_SECONDS:-5}"
VM_PYTHON="${VM_PYTHON:-/usr/local/bin/managed_python3}"
TOOLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Apple's IPSW names: UniversalMac_<version>_<build>_Restore.ipsw.
IPSW_PATTERN='^UniversalMac_([0-9]+(\.[0-9]+)*)_([0-9]+[A-Z][0-9]+[a-z]?)_Restore\.ipsw$'
# The bases base makes, which new picks the newest of.
BASE_PATTERN='^macos-[0-9]+(\.[0-9]+)*-[0-9]+[A-Z][0-9]+[a-z]?$'
# Said with every failure to reach a VM, since it is the cause the script cannot see or fix.
LOCAL_NETWORK_HINT="if ssh or nc said \"No route to host\", give the terminal app Local Network permission in System Settings > Privacy & Security > Local Network"

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { echo "$(stamp) $*" >&2; }
fatal() {
    echo "FATAL (exit $1): $2" >&2
    exit "$1"
}
usage_error() {
    [ -z "${1:-}" ] || echo "$1" >&2
    [ -n "${1:-}" ] || usage >&2
    exit "${EXIT_USAGE}"
}

SUBCOMMAND="${1:-}"
VM_NAME=""
ZIP_URL=""
IPSW_PATH=""
REMOTE_COMMAND=()
SHOT_FILE=""
case "${SUBCOMMAND}" in
    -h | --help) usage; exit 0 ;;
    base) [ "$#" -le 2 ] || usage_error; IPSW_PATH="${2:-}" ;;
    new | timeline) [ "$#" -eq 2 ] || usage_error; VM_NAME="$2" ;;
    install)
        [ "$#" -eq 2 ] || [ "$#" -eq 3 ] || usage_error
        VM_NAME="$2"
        ZIP_URL="${3:-}"
        ;;
    ssh)
        [ "$#" -ge 2 ] || usage_error
        VM_NAME="$2"
        REMOTE_COMMAND=("${@:3}")
        ;;
    shot)
        [ "$#" -eq 3 ] || usage_error
        VM_NAME="$2"
        SHOT_FILE="$3"
        [[ "${SHOT_FILE}" == *.png ]] || usage_error "a capture's file name ends in .png: ${SHOT_FILE}"
        ;;
    *) usage_error ;;
esac
# A VM name becomes a file name here and an argument to tart, so it is one plain word.
if [ -n "${VM_NAME}" ] && ! [[ "${VM_NAME}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
    usage_error "a VM name is letters, digits, '.', '_' and '-': ${VM_NAME}"
fi
# A zip URL is pasted into a remote command, so it is https and nothing a shell reads specially.
if [ -n "${ZIP_URL}" ] && ! [[ "${ZIP_URL}" =~ ^https://[A-Za-z0-9./_%+=-]+\.zip$ ]]; then
    usage_error "a zip URL is https:// and ends in .zip, with no query: ${ZIP_URL}"
fi
# The login goes into ssh's user@host, the sudoers line and tart's comma-separated provisioning.
[[ "${VM_USER}" =~ ^[a-z_][a-z0-9_-]*$ ]] || usage_error "VM_USER is lowercase letters, digits, '_' and '-': ${VM_USER}"
[[ "${VM_PASSWORD}" != *,* ]] || usage_error "VM_PASSWORD has no comma, since tart's --provisioning-opts splits on commas"
# Virtualization's guest provisioning refuses a shorter password (VZErrorDomain Code=40003).
[ "${#VM_PASSWORD}" -ge 14 ] || usage_error "VM_PASSWORD is 14 characters or more, which guest provisioning requires"
[[ "${VM_DISK_GB}" =~ ^[1-9][0-9]*$ ]] && [[ "${VM_MIN_FREE_GB}" =~ ^[0-9]+$ ]] \
    || usage_error "VM_DISK_GB and VM_MIN_FREE_GB are whole numbers of GB"

# --- Shared steps, in the order of their exit codes. ---

check_tools() {
    local tool
    for tool in tart jq ssh ssh-keygen nc curl; do
        command -v "${tool}" >/dev/null \
            || fatal "${EXIT_TOOLS}" "${tool} is not on PATH (Tart is at /usr/local/bin/tart once installed; jq is /usr/bin/jq from macOS 15)"
    done
}

SCRATCH=""
make_state() {
    mkdir -p "${VM_STATE_DIR}" && chmod 700 "${VM_STATE_DIR}" \
        || fatal "${EXIT_STATE_DIR}" "${VM_STATE_DIR} could not be made"
    SCRATCH="$(mktemp -d "${VM_STATE_DIR}/run.XXXXXX")" \
        || fatal "${EXIT_STATE_DIR}" "no scratch folder could be made in ${VM_STATE_DIR}"
    trap 'rm -rf "${SCRATCH}"' EXIT
}

# Made on first use, and again when either half is gone, such as after $TMPDIR was cleared; a VM
# made with an earlier key gets this one through the password (ensure_login).
make_key() {
    [ -s "${SSH_PRIVATE_KEY}" ] && [ -s "${SSH_PUBLIC_KEY}" ] && return 0
    rm -f "${SSH_PRIVATE_KEY}" "${SSH_PUBLIC_KEY}"
    say "making the test VMs' key pair ${SSH_PRIVATE_KEY}"
    ssh-keygen -q -t ed25519 -N "" -C downtimer-clean-mac-vm -f "${SSH_PRIVATE_KEY}" </dev/null \
        || fatal "${EXIT_KEYGEN}" "ssh-keygen could not make ${SSH_PRIVATE_KEY}"
}

# The IPSW base uses: the path given, or the newest by version, then build, in VM_IPSW_DIR. Its
# name gives the base's, and a size that differs from AutoPkg's .info.json beside it is a download
# that did not finish.
IPSW_VERSION=""
BASE_NAME=""
find_ipsw() {
    local file newest name expected actual
    if [ -z "${IPSW_PATH}" ]; then
        newest="$(
            for file in "${VM_IPSW_DIR}"/UniversalMac_*_Restore.ipsw; do
                name="${file##*/}"
                [ -f "${file}" ] && [[ "${name}" =~ ${IPSW_PATTERN} ]] || continue
                printf '%s %s %s\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[3]}" "${file}"
            done | sort -t ' ' -k1,1V -k2,2V | tail -n 1
        )"
        [ -n "${newest}" ] \
            || fatal "${EXIT_NO_IPSW}" "no UniversalMac_<version>_<build>_Restore.ipsw in ${VM_IPSW_DIR}; autopkg run com.github.autopkg.arubdesu-recipes.appleipsw.download fetches the newest, or name one: base <path>"
        # Version and build hold no space, so the path is everything after the second one.
        IPSW_PATH="${newest#* * }"
    fi
    [ -f "${IPSW_PATH}" ] || fatal "${EXIT_NO_IPSW}" "${IPSW_PATH} is not a file"
    name="${IPSW_PATH##*/}"
    [[ "${name}" =~ ${IPSW_PATTERN} ]] \
        || fatal "${EXIT_NO_IPSW}" "${name} is not named UniversalMac_<version>_<build>_Restore.ipsw, which gives the base its name"
    IPSW_VERSION="${BASH_REMATCH[1]}"
    BASE_NAME="macos-${IPSW_VERSION}-${BASH_REMATCH[3]}"
    if [ -f "${IPSW_PATH}.info.json" ]; then
        expected="$(jq -r '.file_size // empty' "${IPSW_PATH}.info.json" 2>/dev/null)" || expected=""
        actual="$(stat -f %z "${IPSW_PATH}")"
        [ -z "${expected}" ] || [ "${expected}" = "${actual}" ] \
            || fatal "${EXIT_NO_IPSW}" "${name} is ${actual} bytes and its .info.json says ${expected}, so its download did not finish"
    fi
    say "IPSW ${IPSW_PATH} (macOS ${IPSW_VERSION}), base ${BASE_NAME}"
}

# The VM's state from `tart list --format json`: running, stopped, suspended, or nothing when
# there is no VM of that name.
vm_state() {
    tart list --format json | jq -r --arg name "$1" '.[] | select(.Name == $name) | .State'
}

# Tart reads a local IPSW in place and makes the VM in its own tmp folder on the same volume,
# then moves it, so the need is the disk alone: a sparse file of VM_DISK_GB that fills as macOS
# installs and runs. df's available space leaves out what APFS could purge, so Finder may show more.
check_space() {
    local folder="${TART_HOME:-${HOME}/.tart}" available_kb need_kb
    [ -d "${folder}" ] || folder="${HOME}"
    available_kb="$(df -Pk "${folder}" | awk 'NR == 2 { print $4 }')"
    need_kb=$((VM_MIN_FREE_GB * 1000 * 1000 * 1000 / 1024))
    [ -n "${available_kb}" ] && [ "${available_kb}" -ge "${need_kb}" ] \
        || fatal "${EXIT_LOW_SPACE}" "$((${available_kb:-0} * 1024 / 1000 / 1000 / 1000)) GB is free on ${folder}'s volume and base needs ${VM_MIN_FREE_GB} GB (VM_MIN_FREE_GB) for a ${VM_DISK_GB} GB disk (VM_DISK_GB); free space, or lower either"
    say "$((available_kb * 1024 / 1000 / 1000 / 1000)) GB free, ${VM_MIN_FREE_GB} GB needed"
}

create_base() {
    say "creating ${BASE_NAME} from ${IPSW_PATH##*/} with a ${VM_DISK_GB} GB disk; macOS installs now"
    tart create "${BASE_NAME}" --from-ipsw "${IPSW_PATH}" --disk-size "${VM_DISK_GB}" \
        || fatal "${EXIT_CREATE}" "tart create ${BASE_NAME} --from-ipsw ${IPSW_PATH} failed"
}

require_vm() {
    [ -n "$(vm_state "$1")" ] || fatal "${EXIT_NO_VM}" "tart list has no VM named $1"
}

# The newest base by version, then build, among the VMs tart list names macos-<version>-<build>.
newest_base() {
    tart list --format json | jq -r '.[].Name' | grep -E "${BASE_PATTERN}" \
        | awk -F- '{ print $2 " " $3 " " $0 }' | sort -t ' ' -k1,1V -k2,2V | tail -n 1 \
        | cut -d ' ' -f 3 || true
}

require_absent() {
    [ -z "$(vm_state "$1")" ] \
        || fatal "${EXIT_VM_EXISTS}" "a VM named $1 already exists; tart delete $1 first, or pick another name"
}

# Each VM has its own known_hosts file, removed when a VM of that name is made, because Tart
# hands the same addresses to the next VM and each VM has its own host key.
known_hosts_for() { echo "${VM_STATE_DIR}/$1.known_hosts"; }

# The VM this run cloned, the only one start_vm deletes when it cannot start it. A base this run
# created is never deleted, since its install is the long step.
CLONED_VM=""
clone_vm() {
    local source="$1" target="$2"
    say "cloning ${source} to ${target}"
    tart clone "${source}" "${target}" || fatal "${EXIT_CLONE}" "tart clone ${source} ${target} failed"
    CLONED_VM="${target}"
    rm -f "$(known_hosts_for "${target}")"
}

# tart run stays in the foreground for as long as the VM runs and owns its window, so it runs in
# the background with its output in the state folder, and outlives this script. Returns 0 once
# the VM is running, 1 when tart run ended before that, and 2 when the looks ran out. Arguments
# after the name, such as --provisioning-opts, go to tart run. --no-audio, because Tart's audio
# pass-through includes the microphone, and macOS asks to allow microphone access each time a VM
# with it starts. No test here plays or records sound.
launch_vm() {
    local name="$1" output="$2" runner try
    shift 2
    nohup tart run --no-audio "${name}" "$@" >"${output}" 2>&1 </dev/null &
    runner=$!
    disown "${runner}" 2>/dev/null || true
    for ((try = 1; try <= VM_WAIT_TRIES; try++)); do
        [ "$(vm_state "${name}")" = running ] && return 0
        # Asked again once tart run has ended, since it may have ended after the look above.
        if ! kill -0 "${runner}" 2>/dev/null; then
            [ "$(vm_state "${name}")" = running ] && return 0
            return 1
        fi
        sleep "${VM_POLL_SECONDS}"
    done
    return 2
}

# A tart run that ends with VZErrorDomain Code=1 ("The virtual machine failed to start. …
# Internal Virtualization error.") is started once more after VM_START_RETRY_SECONDS, because a
# second tart run right after it has started the VM each time it happened. When that second start
# fails too, the clone this run made is deleted, so the same name works on the next run.
start_vm() {
    local name="$1" output="${VM_STATE_DIR}/$1.tart-run.log" status=0
    shift
    say "starting ${name} (its window opens; tart run's output goes to ${output})"
    launch_vm "${name}" "${output}" "$@" || status=$?
    if [ "${status}" -eq 1 ] && grep -q "VZErrorDomain Code=1 " "${output}" 2>/dev/null; then
        say "tart run ${name} ended with a Virtualization framework error; starting it once more in ${VM_START_RETRY_SECONDS}s"
        sleep "${VM_START_RETRY_SECONDS}"
        status=0
        launch_vm "${name}" "${output}" "$@" || status=$?
        if [ "${status}" -ne 0 ] && [ "${name}" = "${CLONED_VM}" ]; then
            say "deleting ${name}, which this run cloned, so the name can be used again"
            tart delete "${name}" || say "tart delete ${name} failed; delete it before using the name again"
        fi
    fi
    case "${status}" in
        0) return 0 ;;
        1) fatal "${EXIT_START}" "tart run ${name} ended before the VM was running: $(tail -n 3 "${output}" 2>/dev/null | tr '\n' ' ')" ;;
        *) fatal "${EXIT_START}" "${name} was not running after ${VM_WAIT_TRIES} looks; tart run's output is in ${output}" ;;
    esac
}

# A guest older than macOS 27 cannot be provisioned, so Setup Assistant is done by hand. Return
# alone goes on. Anything typed first, or the end of input, stops the run.
confirm_setup() {
    local name="$1" answer=""
    cat >&2 <<STEP

Setup Assistant, by hand in ${name}'s window (tart provisions only a macOS 27 or later guest):
  1. Language, Country or Region, and the screens before the account: any choice.
  2. Migration Assistant: Not Now.
  3. Sign In with Your Apple Account: Set Up Later, then Skip.
  4. Terms and Conditions: Agree, then Agree.
  5. Create a Mac Account: Full Name ${VM_USER}, Account Name ${VM_USER}, Password ${VM_PASSWORD}.
  6. Every later screen: Continue, Not Now or Set Up Later, and leave FileVault off.
  7. At the desktop, System Settings > General > Sharing: turn Remote Login on.
  8. System Settings > Users & Groups > Automatically log in as: ${VM_USER}, then the password.

STEP
    printf '%s' "Return once all of it is done, anything else to stop: " >&2
    if ! IFS= read -r answer; then
        echo >&2
        fatal "${EXIT_NOT_CONFIRMED}" "no confirmation of Setup Assistant's steps; ${name} is still running"
    fi
    [ -z "${answer}" ] \
        || fatal "${EXIT_NOT_CONFIRMED}" "answered '${answer}'; only Return goes on, and ${name} is still running"
}

VM_IP=""
wait_for_ip() {
    local name="$1" try
    for ((try = 1; try <= VM_WAIT_TRIES; try++)); do
        VM_IP="$(tart ip "${name}" 2>/dev/null)" || VM_IP=""
        [ -n "${VM_IP}" ] && { say "${name} is at ${VM_IP}"; return 0; }
        sleep "${VM_POLL_SECONDS}"
    done
    fatal "${EXIT_NO_IP}" "tart ip ${name} gave no address after ${VM_WAIT_TRIES} looks"
}

wait_for_port() {
    local try
    for ((try = 1; try <= VM_WAIT_TRIES; try++)); do
        nc -z -G 3 "${VM_IP}" 22 >/dev/null 2>&1 && return 0
        sleep "${VM_POLL_SECONDS}"
    done
    fatal "${EXIT_NO_SSH_PORT}" "port 22 on ${VM_IP} did not answer after ${VM_WAIT_TRIES} looks; ${LOCAL_NETWORK_HINT}"
}

# The options every ssh call uses, the printed command included.
ssh_options() {
    local name="$1"
    SSH_OPTIONS=(
        -o ConnectTimeout=10
        -o StrictHostKeyChecking=accept-new
        -o "UserKnownHostsFile=$(known_hosts_for "${name}")"
        -o IdentitiesOnly=yes
        -o IdentityAgent=none
        -i "${SSH_PRIVATE_KEY}"
    )
}

# One command in the VM with the key, its input closed so it never reads the Return prompt's
# answer, its errors kept for fatal_ssh.
vm_ssh() {
    ssh -o BatchMode=yes "${SSH_OPTIONS[@]}" "${VM_USER}@${VM_IP}" "$1" </dev/null 2>"${SCRATCH}/ssh.err"
}

# A failed vm_ssh stops the run with the code given, ssh's own error, and the Local Network hint
# when ssh could not connect (its 255).
fatal_ssh() {
    local code="$1" status="$2" message="$3" detail
    detail="$(tr '\n' ' ' <"${SCRATCH}/ssh.err" 2>/dev/null || true)"
    [ "${status}" -ne 255 ] || message="${message}; ${LOCAL_NETWORK_HINT}"
    fatal "${code}" "${message} (exit ${status}${detail:+: ${detail}})"
}

# The password login: OpenSSH's own askpass hook answers the prompt with VM_PASSWORD, since
# sshpass is not on a stock Mac. The key is appended only when authorized_keys lacks that line.
install_key() {
    local askpass="${SCRATCH}/askpass" status=0
    printf '#!/bin/sh\nprintf "%%s\\n" "${DOWNTIMER_VM_PASSWORD}"\n' >"${askpass}"
    chmod 700 "${askpass}"
    say "installing ${SSH_PUBLIC_KEY} as ${VM_USER}'s authorized key"
    DOWNTIMER_VM_PASSWORD="${VM_PASSWORD}" SSH_ASKPASS="${askpass}" SSH_ASKPASS_REQUIRE=force \
        ssh -o BatchMode=no -o PubkeyAuthentication=no \
        -o PreferredAuthentications=keyboard-interactive,password -o NumberOfPasswordPrompts=1 \
        "${SSH_OPTIONS[@]}" "${VM_USER}@${VM_IP}" \
        'umask 077 && mkdir -p .ssh && touch .ssh/authorized_keys && key="$(cat)" && { grep -qxF "${key}" .ssh/authorized_keys || printf "%s\n" "${key}" >>.ssh/authorized_keys; }' \
        <"${SSH_PUBLIC_KEY}" 2>"${SCRATCH}/ssh.err" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_KEY_INSTALL}" "${status}" "the key could not be installed with ${VM_USER}'s password"
}

# The key first; when it is refused, as on a VM made with an earlier key pair or never given
# one, the key goes in with the password and the key is tried once more.
ensure_login() {
    local status=0
    vm_ssh true && return 0
    say "the key was refused; installing it with ${VM_USER}'s password"
    install_key
    vm_ssh true || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_KEY_LOGIN}" "${status}" "ssh with ${SSH_PRIVATE_KEY} to ${VM_USER}@${VM_IP} failed after the key was installed"
}

# --- base, after the key. ---

# sudo without a password for VM_USER, through visudo so a bad line is refused. The password goes
# on ssh's input, which sudo -S reads, and never on a command line. Skipped when sudo -n works.
allow_sudo() {
    local inner remote status=0
    inner="mkdir -p /etc/sudoers.d && printf '%s ALL=(ALL) NOPASSWD: ALL\\n' ${VM_USER} | EDITOR=tee /usr/sbin/visudo /etc/sudoers.d/${VM_USER}-nopasswd >/dev/null"
    printf -v remote 'sudo -n true 2>/dev/null || sudo -S -p "" /bin/sh -c %q' "${inner}"
    say "passwordless sudo for ${VM_USER}"
    ssh -o BatchMode=yes "${SSH_OPTIONS[@]}" "${VM_USER}@${VM_IP}" "${remote}" \
        <<<"${VM_PASSWORD}" 2>"${SCRATCH}/ssh.err" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_SUDO}" "${status}" "passwordless sudo could not be set up with ${VM_USER}'s password"
}

# What Setup Assistant would have chosen and a test VM needs: no sleep, no screen saver,
# English (US) with a U.S. keyboard, and this Mac's time zone. Each is its own line, since the
# VM's login shell is zsh, which does not split a variable into words. Spotlight stays on, since
# Downtimer's checks use mdfind.
apply_settings() {
    local zone remote status=0 keyboard
    zone="${VM_TIME_ZONE:-$(readlink /etc/localtime 2>/dev/null || true)}"
    zone="${zone#*/zoneinfo/}"
    [[ "${zone}" =~ ^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$ ]] || zone=UTC
    keyboard='<dict><key>InputSourceKind</key><string>Keyboard Layout</string><key>KeyboardLayout ID</key><integer>0</integer><key>KeyboardLayout Name</key><string>U.S.</string></dict>'
    printf -v remote '%s\n' \
        'set -e' \
        'sudo -n pmset -a sleep 0 displaysleep 0 disksleep 0' \
        'sudo -n defaults write /Library/Preferences/com.apple.screensaver loginWindowIdleTime 0' \
        'defaults -currentHost write com.apple.screensaver idleTime 0' \
        'sudo -n defaults write /Library/Preferences/.GlobalPreferences AppleLanguages -array en-US' \
        'sudo -n defaults write /Library/Preferences/.GlobalPreferences AppleLocale -string en_US' \
        'sudo -n defaults write /Library/Preferences/.GlobalPreferences Country -string US' \
        'defaults write NSGlobalDomain AppleLanguages -array en-US' \
        'defaults write NSGlobalDomain AppleLocale -string en_US' \
        "keyboard='${keyboard}'" \
        'sudo -n defaults write /Library/Preferences/com.apple.HIToolbox AppleEnabledInputSources -array "${keyboard}"' \
        'sudo -n defaults write /Library/Preferences/com.apple.HIToolbox AppleSelectedInputSources -array "${keyboard}"' \
        'sudo -n defaults write /Library/Preferences/com.apple.HIToolbox AppleCurrentKeyboardLayoutInputSourceID -string com.apple.keylayout.US' \
        'defaults write com.apple.HIToolbox AppleEnabledInputSources -array "${keyboard}"' \
        'defaults write com.apple.HIToolbox AppleSelectedInputSources -array "${keyboard}"' \
        'defaults write com.apple.HIToolbox AppleCurrentKeyboardLayoutInputSourceID -string com.apple.keylayout.US' \
        "sudo -n ln -sf /var/db/timezone/zoneinfo/${zone} /etc/localtime"
    say "sleep and screen saver off, English (US), U.S. keyboard, time zone ${zone}"
    vm_ssh "${remote}" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_SETTINGS}" "${status}" "the sleep, screen saver, language, keyboard or time zone setting failed in the VM"
}

# The servers in resolver #1 of this Mac's DNS configuration, read now and never stored, without
# loopback or link-local ones the VM cannot reach.
host_resolvers() {
    scutil --dns | awk '
        /^DNS configuration \(for scoped/ { exit }
        /^resolver #/ { block = $2 }
        block == "#1" && $1 ~ /^nameserver\[/ { print $3 }
    ' | grep -Ev '^(127\.|::1$)|%' || true
}

set_dns() {
    local servers listing service status=0 quoted
    servers="${VM_DNS:-$(host_resolvers | tr '\n' ' ')}"
    # Unquoted on purpose: one space between servers, none around them.
    servers="$(echo ${servers})"
    [ -n "${servers}" ] \
        || fatal "${EXIT_DNS_SET}" "scutil --dns names no usable server in resolver #1; set VM_DNS, such as VM_DNS=\"1.1.1.1 1.0.0.1\""
    listing="$(vm_ssh 'networksetup -listallnetworkservices')" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_DNS_SET}" "${status}" "networksetup -listallnetworkservices failed in the VM"
    # The first line explains the asterisk that marks a disabled service.
    service="$(awk 'NR > 1 && !/^\*/ { print; exit }' <<<"${listing}")"
    [ -n "${service}" ] || fatal "${EXIT_DNS_SET}" "the VM lists no enabled network service"
    printf -v quoted '%q ' "${service}" ${servers}
    say "VM DNS: ${service} -> ${servers}"
    vm_ssh "sudo -n networksetup -setdnsservers ${quoted}" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_DNS_SET}" "${status}" "networksetup -setdnsservers failed in the VM"
}

# A macOS installed from an IPSW keeps Gatekeeper's default, App Store & Known Developers, so
# this only reads it. From macOS 15 spctl cannot turn it back on, so a base that has it off is
# set in System Settings by hand.
check_gatekeeper() {
    local status=0 verdict
    verdict="$(vm_ssh 'spctl --status 2>&1')" || status=$?
    [ "${status}" -eq 0 ] && [ "${verdict}" = "assessments enabled" ] \
        || fatal "${EXIT_GATEKEEPER_OFF}" "spctl --status in the VM says '${verdict}' (exit ${status}), not 'assessments enabled'; set System Settings > Privacy & Security > Allow applications from > App Store & Known Developers in its window and run base again"
    say "Gatekeeper: assessments enabled"
}

check_dns() {
    local status=0
    vm_ssh "curl -sSI https://${UPDATE_HOST}/index.xml >/dev/null" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_DNS_CHECK}" "${status}" "the VM could not fetch https://${UPDATE_HOST}/index.xml, so its DNS or network does not work"
}

# The newest build's zip, as releases/latest.json names it, relative to the host.
latest_zip_url() {
    local pointer zip
    pointer="$(curl -q -fsS --proto '=https' "https://${UPDATE_HOST}/releases/latest.json")" \
        || fatal "${EXIT_LATEST}" "https://${UPDATE_HOST}/releases/latest.json could not be fetched"
    zip="$(jq -r '.zip // empty' <<<"${pointer}" 2>/dev/null)" || zip=""
    [[ "${zip}" =~ ^/releases/[A-Za-z0-9._/-]+\.zip$ ]] && [[ "${zip}" != *..* ]] \
        || fatal "${EXIT_LATEST}" "releases/latest.json names no zip under /releases/: ${pointer}"
    echo "https://${UPDATE_HOST}${zip}"
}

# Downloads a zip in the VM and unpacks it into the folder given, or a new temporary one when
# none is, printing the folder. curl sets no quarantine, unlike a browser download.
download_in_vm() {
    local url="$1" destination="${2:-}" remote status=0 folder
    printf -v remote 'set -e; folder="$(mktemp -d)"; cd "${folder}"; curl -q -fsSLO %q; ditto -xk %q %q; echo "${folder}"' \
        "${url}" "${url##*/}" "${destination:-.}"
    say "downloading ${url} in the VM"
    folder="$(vm_ssh "${remote}")" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_DOWNLOAD}" "${status}" "the VM could not download or unpack ${url}"
    echo "${folder}"
}

# spctl prints its verdict on stderr and exits non-zero for a rejection, so both are kept.
assess_in_vm() {
    vm_ssh "spctl --assess -vv $(printf '%q' "$1") 2>&1" || true
}

verify_gatekeeper() {
    local name="$1" url folder verdict
    url="$(latest_zip_url)"
    folder="$(download_in_vm "${url}")"
    verdict="$(assess_in_vm "${folder}/Downtimer.app")"
    echo "${verdict}" >&2
    vm_ssh "rm -rf $(printf '%q' "${folder}")" || true
    grep -q ': accepted$' <<<"${verdict}" && grep -q '^source=Notarized Developer ID$' <<<"${verdict}" \
        || fatal "${EXIT_NOT_ACCEPTED}" "Gatekeeper did not accept ${url##*/} as Notarized Developer ID; check the Allow applications from setting in ${name}, and run base again"
    say "Gatekeeper accepts ${url##*/}"
}

shut_down() {
    local name="$1" try
    say "shutting ${name} down"
    vm_ssh 'sudo -n shutdown -h now' || true
    for ((try = 1; try <= VM_WAIT_TRIES; try++)); do
        [ "$(vm_state "${name}")" = stopped ] && { say "${name} is stopped"; return 0; }
        sleep "${VM_POLL_SECONDS}"
    done
    fatal "${EXIT_NOT_STOPPED}" "${name} was not stopped after ${VM_WAIT_TRIES} looks; tart stop ${name} stops it"
}

# --- install, which starts its VM, and timeline, which needs it running. ---

require_running() {
    [ "$(vm_state "$1")" = running ] \
        || fatal "${EXIT_NOT_RUNNING}" "$1 is not running; tart run --no-audio $1 & starts it"
}

open_app() {
    local status=0
    vm_ssh 'open /Applications/Downtimer.app' || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_OPEN}" "${status}" "open /Applications/Downtimer.app failed in the VM"
}

# The updater's lines from the unified log, which only root reads in full over ssh.
updater_log_lines() {
    local status=0 lines
    lines="$(vm_ssh "sudo -n log show --last ${VM_LOG_HOURS}h --style compact --predicate 'process == \"Downtimer\"'")" \
        || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_LOG}" "${status}" "sudo log show failed in the VM"
    grep -E 'Downtimer: (update|hand-off):' <<<"${lines}" || true
}

# From the last "installed; restarting" line to the next line from another process: how long
# the swap's relaunch took. Times are the compact style's second field, HH:MM:SS.mmm.
restart_seconds() {
    awk '
        function seconds(clock,   parts) {
            split(clock, parts, ":")
            return parts[1] * 3600 + parts[2] * 60 + parts[3]
        }
        function pid_of(line,   found) {
            if (match(line, /Downtimer\[[0-9]+/)) return substr(line, RSTART + 10, RLENGTH - 10)
            return ""
        }
        /installed; restarting/ { from = seconds($2); old = pid_of($0); new = ""; next }
        old != "" && new == "" && pid_of($0) != "" && pid_of($0) != old {
            new = pid_of($0)
            gap = seconds($2) - from
            if (gap < 0) gap += 86400
        }
        END {
            if (new == "") { print "restart: no restart to an update in these lines"; exit }
            printf "restart: %.2fs (pid %s -> pid %s)\n", gap, old, new
        }
    '
}

timeline_report() {
    vm_ssh '
folder=/Applications/.Downtimer-update.noindex
echo "== ~/Library/Logs/Downtimer/update.log"; cat ~/Library/Logs/Downtimer/update.log 2>&1
echo "== ~/Library/Logs/Downtimer/bootstrap.log (last 20 lines)"; tail -n 20 ~/Library/Logs/Downtimer/bootstrap.log 2>&1
echo "== ${folder}"; ls -la "${folder}" "${folder}/staged" "${folder}/previous" 2>&1
find "${folder}" -maxdepth 1 -name "*.json" 2>/dev/null | sort | while read -r file; do echo "== ${file}"; cat "${file}"; echo; done
echo "== installed CFBundleVersion"; /usr/libexec/PlistBuddy -c "Print :CFBundleVersion" /Applications/Downtimer.app/Contents/Info.plist 2>&1
' || true
}

# --- shot, which reads the window on this Mac and nothing in the VM. ---

# MacAdmins Python ships PyObjC's Quartz, which finds the window; screencapture is in /usr/sbin,
# which an agent's PATH may lack.
SCREENCAPTURE=""
check_shot_tools() {
    [ -x "${VM_PYTHON}" ] \
        || fatal "${EXIT_NO_PYTHON}" "${VM_PYTHON} is not executable; shot needs MacAdmins Python, or VM_PYTHON naming a Python with PyObjC's Quartz"
    SCREENCAPTURE="$(PATH="${PATH}:/usr/sbin" command -v screencapture)" \
        || fatal "${EXIT_NO_PYTHON}" "screencapture is not on PATH or in /usr/sbin"
}

# The window's number from tools/vm_window.py, whose reason is kept when it finds none.
WINDOW_NUMBER=""
find_window() {
    local name="$1" status=0
    WINDOW_NUMBER="$("${VM_PYTHON}" -I "${TOOLS_DIR}/vm_window.py" "${name}" 2>"${SCRATCH}/window.err")" \
        || status=$?
    [ "${status}" -eq 0 ] && [[ "${WINDOW_NUMBER}" =~ ^[0-9]+$ ]] \
        || fatal "${EXIT_NO_WINDOW}" "no window of ${name} to capture: $(tr '\n' ' ' <"${SCRATCH}/window.err")"
}

# -x without the camera sound, -o without the window's shadow, -l that window alone.
capture_window() {
    local file="$1"
    "${SCREENCAPTURE}" -x -o -l "${WINDOW_NUMBER}" "${file}" && [ -s "${file}" ] \
        || fatal "${EXIT_CAPTURE}" "screencapture of window ${WINDOW_NUMBER} into ${file} failed"
}

# --- The subcommands. ---

# A new base is created, then started with tart's guest provisioning on a macOS 27 or later
# guest, which skips Setup Assistant. An existing one is set up again: started when stopped, and
# never created or provisioned.
make_base() {
    local state major provisioning=()
    find_ipsw
    state="$(vm_state "${BASE_NAME}")"
    major="${IPSW_VERSION%%.*}"
    if [ -z "${state}" ]; then
        check_space
        create_base
        rm -f "$(known_hosts_for "${BASE_NAME}")"
        [ "${major}" -lt 27 ] \
            || provisioning=("--provisioning-opts=fullName=${VM_USER},username=${VM_USER},password=${VM_PASSWORD},logsInAutomatically=true,enablesRemoteLogin=true")
        state=stopped
    else
        say "${BASE_NAME} exists (${state}); setting it up again"
    fi
    [ "${state}" = running ] || start_vm "${BASE_NAME}" ${provisioning[@]+"${provisioning[@]}"}
    [ "${major}" -ge 27 ] || confirm_setup "${BASE_NAME}"
    wait_for_ip "${BASE_NAME}"
    wait_for_port
    ssh_options "${BASE_NAME}"
    ensure_login
    allow_sudo
    apply_settings
    set_dns
    check_gatekeeper
    check_dns
    verify_gatekeeper "${BASE_NAME}"
    shut_down "${BASE_NAME}"
    say "${BASE_NAME} is ready; tools/clean_mac_vm.sh new <name> clones it"
}

new_vm() {
    local command base="${VM_BASE}"
    if [ -z "${base}" ]; then
        base="$(newest_base)"
        [ -n "${base}" ] \
            || fatal "${EXIT_NO_VM}" "tart list has no macos-<version>-<build> base; tools/clean_mac_vm.sh base makes one"
    fi
    require_vm "${base}"
    require_absent "${VM_NAME}"
    clone_vm "${base}" "${VM_NAME}"
    start_vm "${VM_NAME}"
    wait_for_ip "${VM_NAME}"
    wait_for_port
    ssh_options "${VM_NAME}"
    ensure_login
    printf -v command '%q ' ssh "${SSH_OPTIONS[@]}" "${VM_USER}@${VM_IP}"
    say "${VM_NAME} is ready; reach it with:"
    echo "${command% }"
}

# A stopped VM is started as new starts its clone, without provisioning, and is never deleted
# when it does not start, since this run did not clone it.
install_build() {
    local verdict
    require_vm "${VM_NAME}"
    [ "$(vm_state "${VM_NAME}")" = running ] || start_vm "${VM_NAME}"
    wait_for_ip "${VM_NAME}"
    wait_for_port
    ssh_options "${VM_NAME}"
    ensure_login
    if [ -z "${ZIP_URL}" ]; then
        ZIP_URL="$(latest_zip_url)"
    fi
    download_in_vm "${ZIP_URL}" /Applications >/dev/null
    verdict="$(assess_in_vm /Applications/Downtimer.app)"
    echo "${verdict}"
    open_app
    say "opened /Applications/Downtimer.app in ${VM_NAME}"
}

timeline() {
    local lines
    require_vm "${VM_NAME}"
    require_running "${VM_NAME}"
    wait_for_ip "${VM_NAME}"
    ssh_options "${VM_NAME}"
    ensure_login
    lines="$(updater_log_lines)"
    echo "== the updater's log lines, last ${VM_LOG_HOURS}h"
    [ -z "${lines}" ] || echo "${lines}"
    timeline_report
    restart_seconds <<<"${lines}"
}

# The command's own status is the exit, as with ssh itself, so it is not on the ladder. Its input
# is the script's, so a command can read what is piped in.
ssh_vm() {
    local status=0
    require_vm "${VM_NAME}"
    require_running "${VM_NAME}"
    wait_for_ip "${VM_NAME}"
    wait_for_port
    ssh_options "${VM_NAME}"
    ensure_login
    ssh -o BatchMode=yes "${SSH_OPTIONS[@]}" "${VM_USER}@${VM_IP}" ${REMOTE_COMMAND[@]+"${REMOTE_COMMAND[@]}"} \
        || status=$?
    exit "${status}"
}

shot() {
    require_vm "${VM_NAME}"
    require_running "${VM_NAME}"
    check_shot_tools
    find_window "${VM_NAME}"
    capture_window "${SHOT_FILE}"
    say "captured ${VM_NAME}'s window ${WINDOW_NUMBER} into ${SHOT_FILE}"
}

check_tools
make_state
make_key
case "${SUBCOMMAND}" in
    base) make_base ;;
    new) new_vm ;;
    install) install_build ;;
    timeline) timeline ;;
    ssh) ssh_vm ;;
    shot) shot ;;
esac
