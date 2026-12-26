#!/bin/bash
# The maintainer's clean-Mac test VMs, on Tart: a prepped base made once from the pristine vanilla
# image, a clone of it per test, a release installed in a clone, and the updater's timeline read
# back out of it. Everything inside a VM runs over SSH, because the vanilla image has no Tart Guest
# Agent. README.md, "Clean-Mac test VMs", has the control flow and the exit codes.
#
#   tools/clean_mac_vm.sh prepare
#   tools/clean_mac_vm.sh new downtimer-test-1
#   tools/clean_mac_vm.sh install downtimer-test-1 [https://…/Downtimer-<version>-<build>.zip]
#   tools/clean_mac_vm.sh timeline downtimer-test-1
set -euo pipefail

usage() {
    cat <<'USAGE'
usage: tools/clean_mac_vm.sh prepare | new <name> | install <name> [zip URL] | timeline <name> | --help

  prepare    clone the pristine base VM to the prepped base, start it, install your SSH key,
             point its DNS at this Mac's resolvers, turn Gatekeeper's assessments on, wait for
             the one manual click (Allow applications from: App Store & Known Developers),
             check that Gatekeeper accepts the newest published build, and shut it down
  new        clone the prepped base to <name>, start it, wait for SSH, print the ssh command
  install    download a build's zip in <name>, unpack it into /Applications, print Gatekeeper's
             verdict and open it; the zip is the one releases/latest.json names unless a URL
             is given, such as the first nightly's:
             https://upd8s.downtimer.jp.net/Downtimer-0.1.0-20261224.0757.zip
  timeline   print the updater's log lines, update.log, bootstrap.log, the update folder and
             the installed build from <name>, and how long the last restart to an update took

Settings, from the environment:
  VM_BASE         the pristine VM prepare clones (default: golden-gate-clean)
  VM_PREPPED      the prepped base prepare makes and new clones (default: golden-gate-prepped)
  VM_USER         the VM's login (default: admin)
  VM_PASSWORD     its password, used once by prepare to install the key (default: admin)
  VM_DNS          DNS servers for the VM, space-separated (default: this Mac's resolver #1
                  from scutil --dns)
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
USAGE
}

# Fatal exits, ascending in the order the script's text first reaches them. 64 (sysexits'
# EX_USAGE) is outside the ladder because nothing has been attempted. tests/test_clean_mac_vm.py
# holds these contiguous and the README's table equal to them.
EXIT_TOOLS=1
EXIT_STATE_DIR=2
EXIT_KEYGEN=3
EXIT_NO_VM=4
EXIT_VM_EXISTS=5
EXIT_CLONE=6
EXIT_START=7
EXIT_NO_IP=8
EXIT_NO_SSH_PORT=9
EXIT_KEY_INSTALL=10
EXIT_KEY_LOGIN=11
EXIT_DNS_SET=12
EXIT_GATEKEEPER_ENABLE=13
EXIT_DNS_CHECK=14
EXIT_NOT_CONFIRMED=15
EXIT_LATEST=16
EXIT_DOWNLOAD=17
EXIT_NOT_ACCEPTED=18
EXIT_NOT_STOPPED=19
EXIT_NOT_RUNNING=20
EXIT_OPEN=21
EXIT_LOG=22
EXIT_USAGE=64

VM_BASE="${VM_BASE:-golden-gate-clean}"
VM_PREPPED="${VM_PREPPED:-golden-gate-prepped}"
VM_USER="${VM_USER:-admin}"
VM_PASSWORD="${VM_PASSWORD:-admin}"
VM_STATE_DIR="${VM_STATE_DIR:-${TMPDIR:-/tmp}/downtimer-clean-mac-vm}"
# The script's own key pair for test VMs, never the maintainer's, so no agent is asked.
SSH_PRIVATE_KEY="${VM_STATE_DIR}/vm_ed25519"
SSH_PUBLIC_KEY="${SSH_PRIVATE_KEY}.pub"
UPDATE_HOST="${UPDATE_HOST:-upd8s.downtimer.jp.net}"
VM_LOG_HOURS="${VM_LOG_HOURS:-6}"
VM_WAIT_TRIES="${VM_WAIT_TRIES:-90}"
VM_POLL_SECONDS="${VM_POLL_SECONDS:-2}"
VM_START_RETRY_SECONDS="${VM_START_RETRY_SECONDS:-5}"
# Said with every failure to reach a VM, since it is the cause the script cannot see or fix.
LOCAL_NETWORK_HINT="if ssh or nc said \"No route to host\", give the terminal app Local Network permission in System Settings > Privacy & Security > Local Network"

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
say() { echo "$(stamp) $*" >&2; }
fatal() {
    echo "FATAL (exit $1): $2" >&2
    exit "$1"
}

SUBCOMMAND="${1:-}"
VM_NAME=""
ZIP_URL=""
case "${SUBCOMMAND}" in
    -h | --help) usage; exit 0 ;;
    prepare) [ "$#" -eq 1 ] || { usage >&2; exit "${EXIT_USAGE}"; } ;;
    new | timeline) [ "$#" -eq 2 ] || { usage >&2; exit "${EXIT_USAGE}"; }; VM_NAME="$2" ;;
    install)
        [ "$#" -eq 2 ] || [ "$#" -eq 3 ] || { usage >&2; exit "${EXIT_USAGE}"; }
        VM_NAME="$2"
        ZIP_URL="${3:-}"
        ;;
    *) usage >&2; exit "${EXIT_USAGE}" ;;
esac
# A VM name becomes a file name here and an argument to tart, so it is one plain word.
if [ -n "${VM_NAME}" ] && ! [[ "${VM_NAME}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
    echo "a VM name is letters, digits, '.', '_' and '-': ${VM_NAME}" >&2
    exit "${EXIT_USAGE}"
fi
# A zip URL is pasted into a remote command, so it is https and nothing a shell reads specially.
if [ -n "${ZIP_URL}" ] && ! [[ "${ZIP_URL}" =~ ^https://[A-Za-z0-9./_%+=-]+\.zip$ ]]; then
    echo "a zip URL is https:// and ends in .zip, with no query: ${ZIP_URL}" >&2
    exit "${EXIT_USAGE}"
fi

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
# prepped with an earlier key gets this one through the password (ensure_login).
make_key() {
    [ -s "${SSH_PRIVATE_KEY}" ] && [ -s "${SSH_PUBLIC_KEY}" ] && return 0
    rm -f "${SSH_PRIVATE_KEY}" "${SSH_PUBLIC_KEY}"
    say "making the test VMs' key pair ${SSH_PRIVATE_KEY}"
    ssh-keygen -q -t ed25519 -N "" -C downtimer-clean-mac-vm -f "${SSH_PRIVATE_KEY}" </dev/null \
        || fatal "${EXIT_KEYGEN}" "ssh-keygen could not make ${SSH_PRIVATE_KEY}"
}

# The VM's state from `tart list --format json`: running, stopped, suspended, or nothing when
# there is no VM of that name.
vm_state() {
    tart list --format json | jq -r --arg name "$1" '.[] | select(.Name == $name) | .State'
}

require_vm() {
    [ -n "$(vm_state "$1")" ] || fatal "${EXIT_NO_VM}" "tart list has no VM named $1"
}

require_absent() {
    [ -z "$(vm_state "$1")" ] \
        || fatal "${EXIT_VM_EXISTS}" "a VM named $1 already exists; tart delete $1 first, or pick another name"
}

# Each VM has its own known_hosts file, removed when a VM of that name is cloned, because Tart
# hands the same addresses to the next clone and each clone has its own host key.
known_hosts_for() { echo "${VM_STATE_DIR}/$1.known_hosts"; }

# The VM this run cloned, the only one start_vm deletes when it cannot start it.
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
# the VM is running, 1 when tart run ended before that, and 2 when the looks ran out.
launch_vm() {
    local name="$1" output="$2" runner try
    nohup tart run "${name}" >"${output}" 2>&1 </dev/null &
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

# A tart run that ends with a VZErrorDomain error ("The virtual machine failed to start. …
# Internal Virtualization error.") is started once more after VM_START_RETRY_SECONDS, because a
# second tart run right after it has started the VM each time it happened. When that second start
# fails too, the clone this run made is deleted, so the same name works on the next run.
start_vm() {
    local name="$1" output="${VM_STATE_DIR}/$1.tart-run.log" status=0
    say "starting ${name} (its window opens; tart run's output goes to ${output})"
    launch_vm "${name}" "${output}" || status=$?
    if [ "${status}" -eq 1 ] && grep -q VZErrorDomain "${output}" 2>/dev/null; then
        say "tart run ${name} ended with a Virtualization framework error; starting it once more in ${VM_START_RETRY_SECONDS}s"
        sleep "${VM_START_RETRY_SECONDS}"
        status=0
        launch_vm "${name}" "${output}" || status=$?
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

# The key first; when it is refused, as on a VM prepped with an earlier key pair or never given
# one, the key goes in with the password and the key is tried once more.
ensure_login() {
    local status=0
    vm_ssh true && return 0
    say "the key was refused; installing it with ${VM_USER}'s password"
    install_key
    vm_ssh true || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_KEY_LOGIN}" "${status}" "ssh with ${SSH_PRIVATE_KEY} to ${VM_USER}@${VM_IP} failed after the key was installed"
}

# --- prepare, after the key. ---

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

enable_gatekeeper() {
    local status=0
    vm_ssh 'sudo -n spctl --global-enable' || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_GATEKEEPER_ENABLE}" "${status}" "sudo spctl --global-enable failed in the VM"
}

check_dns() {
    local status=0
    vm_ssh "curl -sSI https://${UPDATE_HOST}/index.xml >/dev/null" || status=$?
    [ "${status}" -eq 0 ] || fatal_ssh "${EXIT_DNS_CHECK}" "${status}" "the VM could not fetch https://${UPDATE_HOST}/index.xml, so its DNS or network does not work"
}

# Return alone goes on. Anything typed first, or the end of input, stops the run.
confirm_gatekeeper() {
    local answer=""
    cat >&2 <<STEP

One step by hand, in ${VM_PREPPED}'s window (macOS 15 and later refuse it from the command line):
  System Settings > Privacy & Security > Security > Allow applications from >
  App Store & Known Developers, then the admin password (${VM_PASSWORD}).

STEP
    printf '%s' "Return once it is set, anything else to stop: " >&2
    if ! IFS= read -r answer; then
        echo >&2
        fatal "${EXIT_NOT_CONFIRMED}" "no confirmation of the Gatekeeper setting; ${VM_PREPPED} is still running"
    fi
    [ -z "${answer}" ] \
        || fatal "${EXIT_NOT_CONFIRMED}" "answered '${answer}'; only Return goes on, and ${VM_PREPPED} is still running"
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
    local url folder verdict
    url="$(latest_zip_url)"
    folder="$(download_in_vm "${url}")"
    verdict="$(assess_in_vm "${folder}/Downtimer.app")"
    echo "${verdict}" >&2
    vm_ssh "rm -rf $(printf '%q' "${folder}")" || true
    grep -q ': accepted$' <<<"${verdict}" && grep -q '^source=Notarized Developer ID$' <<<"${verdict}" \
        || fatal "${EXIT_NOT_ACCEPTED}" "Gatekeeper did not accept ${url##*/} as Notarized Developer ID; check the Allow applications from setting, and run prepare again after tart delete ${VM_PREPPED}"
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

# --- install and timeline, which need a running VM. ---

require_running() {
    [ "$(vm_state "$1")" = running ] \
        || fatal "${EXIT_NOT_RUNNING}" "$1 is not running; tart run $1 & starts it"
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

# --- The subcommands. ---

prepare() {
    require_vm "${VM_BASE}"
    require_absent "${VM_PREPPED}"
    clone_vm "${VM_BASE}" "${VM_PREPPED}"
    start_vm "${VM_PREPPED}"
    wait_for_ip "${VM_PREPPED}"
    wait_for_port
    ssh_options "${VM_PREPPED}"
    ensure_login
    set_dns
    enable_gatekeeper
    check_dns
    confirm_gatekeeper
    verify_gatekeeper
    shut_down "${VM_PREPPED}"
    say "${VM_PREPPED} is ready; tools/clean_mac_vm.sh new <name> clones it"
}

new_vm() {
    local command
    require_vm "${VM_PREPPED}"
    require_absent "${VM_NAME}"
    clone_vm "${VM_PREPPED}" "${VM_NAME}"
    start_vm "${VM_NAME}"
    wait_for_ip "${VM_NAME}"
    wait_for_port
    ssh_options "${VM_NAME}"
    ensure_login
    printf -v command '%q ' ssh "${SSH_OPTIONS[@]}" "${VM_USER}@${VM_IP}"
    say "${VM_NAME} is ready; reach it with:"
    echo "${command% }"
}

install_build() {
    local verdict
    require_vm "${VM_NAME}"
    require_running "${VM_NAME}"
    wait_for_ip "${VM_NAME}"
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

check_tools
make_state
make_key
case "${SUBCOMMAND}" in
    prepare) prepare ;;
    new) new_vm ;;
    install) install_build ;;
    timeline) timeline ;;
esac
