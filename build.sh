#!/bin/bash
# Build Downtimer.app into ./build/, stage it into the packaging payload, and copy it into
# ~/Applications for whoever ran the build, then quit the running copy and open the new one. That
# copy is the only thing written outside this repo.
# There is still no installer for anyone else: delivery is a signed .pkg, built separately, and
# the LaunchAgent plists ship inside the bundle, registered by the app through SMAppService with a
# bundle-relative BundleProgram - which is why the bundle can live in either Applications folder.
set -euo pipefail

# After installing, quit the running copy and open the new one (see relaunch_installed). On unless
# --no-relaunch is passed or RELAUNCH=0 is set; INSTALL_DIR="" turns it off too, since nothing is
# installed to open. A usage error is 64 (sysexits' EX_USAGE), outside the ladder of build fatals,
# because nothing has been attempted yet.
RELAUNCH="${RELAUNCH:-1}"
for argument in "$@"; do
    case "${argument}" in
        --no-relaunch) RELAUNCH=0 ;;
        *) echo "usage: build.sh [--no-relaunch]" >&2; exit 64 ;;
    esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="${REPO_ROOT}/build"
APP_BUNDLE="${BUILD_DIR}/Downtimer.app"
BUNDLE_ID="com.github.arubdesu.downtimer"
# The check runs' own app, nested in the main one. Its identifier is what keeps a check process
# from being *the* running Downtimer to Launch Services: under the main identifier, opening the
# app while a check ran failed with error -600. AppIdentity.checksBundleProgram in AppConfig.swift
# and the three check agents' BundleProgram name the executable path below.
CHECKS_BUNDLE_ID="${BUNDLE_ID}.checks"
CHECKS_APP_NAME="Downtimer Checks.app"
CHECKS_EXECUTABLE="DowntimerChecks"
# The Help book: its folder in Contents/Resources and its own CFBundleIdentifier, which the app's
# Info.plist names as CFBundleHelpBookFolder and CFBundleHelpBookName. tools/help_book.py writes
# the book with that identifier, and test_help_book reads both values back from this file.
HELP_BOOK_FOLDER="Downtimer.help"
HELP_BOOK_ID="${BUNDLE_ID}.help"
# The app icon: app/Icon/<name>.icon, compiled by actool, which names Assets.car's icon and the
# .icns after it. tests/test_app_icon.py reads this value back.
ICON_NAME="Downtimer"
APP_VERSION="0.1.1"                       # CFBundleShortVersionString: semver, bumped by hand
# CFBundleVersion: UTC build stamp, monotonic across builds so macOS and munki can order two
# bundles that share a marketing version. Overridable so a packaging run can pin one value across
# repeated builds of the same commit.
#   - UTC, not local: a local-time stamp runs backwards for an hour at the DST fall-back.
#   - YYYYMMDD.HHMM, not YYYYMMDDHHMM: the latter is 2.0e11 and overflows the int32 that
#     CFBundleVersion allows per period-separated component.
#   - Leading zeros in HHMM are stripped when parsed (0814 -> 814) but ordering survives, since
#     the field is fixed-width: 0059 < 0100 < 0814 < 2359.
BUILD_VERSION="${BUILD_VERSION:-$(date -u +%Y%m%d.%H%M)}"
# Empty means ad-hoc, which is what a development loop wants and what every build here has used.
# Set it to a Developer ID **Application** identity for a release:
#
#     SIGNING_IDENTITY="Developer ID Application: Allister Banks (4H5SXJ6NRT)" ./build.sh
#
# The package wants the **Installer** certificate instead, and that one lives in
# packaging/build-info.plist. Two certificates, two steps, and using either in the other's place
# fails with an error that names the certificate rather than the mistake.
SIGNING_IDENTITY="${SIGNING_IDENTITY:-}"
# The experimental updater's Ed25519 public key, base64, sealed into Info.plist as
# DowntimerUpdatePublicEDKey. Empty means the build verifies no archive and so stages nothing,
# whatever UpdateFeedURL says. Print it from the private key file with
# `tools/release_feed.py --key <file> --public-key`; the private half never comes near this script.
UPDATE_PUBLIC_KEY="${UPDATE_PUBLIC_KEY:-}"
# The update feed this build reads when no preference layer sets UpdateFeedURL, sealed into
# Info.plist as DowntimerUpdateFeedURL. A profile or user value always wins, and UpdatesDisabled
# still turns the updater off. Empty seals an empty string, which the app reads as unset, so a
# build without it behaves as one from before the key existed. tools/release.sh passes the
# nightly feed. Only https is accepted, refused below before anything is built: the stager
# refuses plain http anyway, so a build sealing one would ship an updater that never looks.
UPDATE_FEED_URL="${UPDATE_FEED_URL:-}"
# The builder's own Applications folder: user-writable, so installing needs no sudo, and the copy
# Spotlight and Finder should open - otherwise they find the two copies inside this repo. No colon
# in the expansion, so INSTALL_DIR="" skips the copy while an unset variable takes the default.
INSTALL_DIR="${INSTALL_DIR-${HOME}/Applications}"
# Short commit into CFBundleShortVersionString, not CFBundleVersion: a hex SHA contains letters
# and CFBundleVersion takes at most three period-separated integers, so it cannot hold one. This
# is the readable half — it is what matches the 8-character id the GitHub and GitLab interfaces
# show, and it is what makes two builds of one commit identifiable: identical short version,
# different CFBundleVersion. `-mod` matters more than the SHA, since it says the build is not
# reproducible from that commit at all.
if COMMIT_ID="$(git -C "${REPO_ROOT}" rev-parse --short=8 HEAD 2>/dev/null)"; then
    [ -n "$(git -C "${REPO_ROOT}" --work-tree="${REPO_ROOT}" status --porcelain 2>/dev/null)" ] && COMMIT_ID="${COMMIT_ID}-mod"
else
    # A tarball export or a missing git: say so rather than implying a commit nobody can look up.
    COMMIT_ID="nogit"
fi
SHORT_VERSION="${APP_VERSION} (${COMMIT_ID})"
VENDOR_DIR="${APP_BUNDLE}/Contents/Resources/vendor"
CHECKS_APP="${APP_BUNDLE}/Contents/Helpers/${CHECKS_APP_NAME}"
# The interpreter the agents use, so vendored bytecode matches the runtime that loads it.
PYTHON="/usr/local/bin/managed_python3"

INSTALLED="${INSTALL_DIR}/Downtimer.app"
[ -n "${INSTALL_DIR}" ] || RELAUNCH=0
# How long the relaunch waits for a check running from the installed copy to finish, and for the
# menubar copy to quit, before leaving both alone and installing nothing.
CHECK_WAIT_SECONDS="${CHECK_WAIT_SECONDS:-300}"
QUIT_WAIT_SECONDS=20
# Every check holds this lock shared from the end of its start delay until its pass ends
# (artifacts.checks_lock), in the support folder the app uses.
CHECKS_LOCK="${HOME}/Library/Application Support/Downtimer/checks.lock"
# The menubar agent's label, AgentRegistration.menubarLabel.
MENUBAR_LABEL="${BUNDLE_ID}.app"
# Every process running code from the installed bundle, one "pid kind" line each, kind being
# menubar, check, or scheduled for a check an agent started, whose arguments have --splay and which
# may be asleep in that start delay. A running copy maps files the swap would replace.
# Matched by executable, not by arguments: launchd starts an agent with ProgramArguments' first
# element as argv[0], plain "Downtimer", so a scheduled check's arguments never contain the bundle
# path (`Downtimer --run-checks --only apple --splay 600`, measured 2026-12-14) and pgrep -f on the
# path missed every copy launchd started. lsof's txt entry is the executable's real path. The
# daemon itself is managed_python3 running a script from the bundle, and that path is in its
# arguments, whichever copy started it: a check agent, or the menubar's own re-scan.
installed_processes() {
    local pid executable arguments
    for pid in $( { pgrep -x Downtimer; pgrep -x "${CHECKS_EXECUTABLE}"; } || true); do
        # No early exit in the pipeline: under pipefail a reader that quits first fails it.
        executable="$(lsof -a -p "${pid}" -d txt -Fn 2>/dev/null \
            | awk '/^n/ && !found { print substr($0, 2); found = 1 }' || true)"
        arguments="$(ps -o args= -p "${pid}" 2>/dev/null || true)"
        case "${executable}" in
            "${INSTALLED}/Contents/MacOS/Downtimer")
                case "${arguments}" in
                    *--run-checks*) echo "${pid} $(check_kind "${arguments}")" ;;
                    *) echo "${pid} menubar" ;;
                esac ;;
            "${INSTALLED}/Contents/"*) echo "${pid} $(check_kind "${arguments}")" ;;
        esac
    done
    for pid in $(pgrep -f "${INSTALLED}/Contents/Resources/daemon/" || true); do
        echo "${pid} $(check_kind "$(ps -o args= -p "${pid}" 2>/dev/null || true)")"
    done
}
check_kind() {
    case "$1" in
        *" --splay "*) echo scheduled ;;
        *) echo check ;;
    esac
}
installed_copy_running() {
    [ -n "$(installed_processes)" ]
}
# The pids of one kind, space-separated, and their command lines for the log.
installed_pids() {
    installed_processes | awk -v kind="$1" '$2 == kind { printf "%s%s", sep, $1; sep = " " }'
}
describe_pids() {
    local pid
    for pid in "$@"; do
        echo "    ${pid} $(ps -o args= -p "${pid}" 2>/dev/null || echo '(exited)')"
    done
}
# Takes the checks lock exclusively and without waiting, as the updater's install does
# (UpdateDirectoryLock); returns 1 while a check holds it. flock belongs to the open file, so
# descriptor 9 keeps the lock after the Python that took it exits, until release_checks_lock or the
# end of this script. Never called in a subshell, which would drop it.
take_checks_lock() {
    [ -d "${CHECKS_LOCK%/*}" ] || return 0
    exec 9>>"${CHECKS_LOCK}"
    "${PYTHON}" -I -c 'import fcntl, sys
try:
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)'
}
release_checks_lock() {
    exec 9>&-
}
# Whether nothing the swap must wait for is running. With the lock taken, every scheduled check
# left is asleep in its start delay: one that wakes finds its bundle replaced, or the lock held, and
# exits 75 having run nothing (downtimer.run_passes). With the lock held by another copy's check and
# no scheduled check from this one, there is nothing here to wait for.
checks_are_idle() {
    [ -z "$(installed_pids check)" ] || return 1
    take_checks_lock || [ -z "$(installed_pids scheduled)" ]
}
# Leaves nothing running from the installed copy but checks asleep in their start delay, or returns
# 1 having changed nothing it started with. A running check is waited for and never stopped: it
# would publish half a run. The checks go first so that giving up on one leaves the menubar copy
# running as it was. The menubar copy is asked to quit through its own quit
# handler, which exits 0, so the menubar agent's KeepAlive (SuccessfulExit: false) leaves it down
# rather than restarting it from the bundle about to be replaced. The first quit asks the operator
# to let the terminal control Downtimer (Privacy & Security > Automation).
quit_installed_copy() {
    local deadline asleep
    if ! checks_are_idle; then
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) waiting up to ${CHECK_WAIT_SECONDS}s for a check running from ${INSTALLED}:"
        # shellcheck disable=SC2046  # one pid per word
        describe_pids $(installed_pids check) $(installed_pids scheduled)
        deadline=$((SECONDS + CHECK_WAIT_SECONDS))
        while ! checks_are_idle; do
            if [ "${SECONDS}" -ge "${deadline}" ]; then
                echo "a check is still running from ${INSTALLED} after ${CHECK_WAIT_SECONDS}s (CHECK_WAIT_SECONDS):" >&2
                # shellcheck disable=SC2046  # one pid per word
                describe_pids $(installed_pids check) $(installed_pids scheduled) >&2
                return 1
            fi
            sleep 5
        done
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) the check finished"
    fi
    asleep="$(installed_pids scheduled)"
    if [ -n "${asleep}" ]; then
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) not waiting for a scheduled check asleep before its start:"
        # shellcheck disable=SC2086  # one pid per word
        describe_pids ${asleep}
    fi
    [ -n "$(installed_pids menubar)" ] || return 0
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) quitting Downtimer (${BUNDLE_ID}, pid $(installed_pids menubar))"
    # "if it is running": a quit sent to an application that is not running can launch it first.
    if ! osascript -e "tell application id \"${BUNDLE_ID}\" to if it is running then quit" >/dev/null; then
        echo "osascript could not ask Downtimer to quit; allow it under Privacy & Security > Automation, or quit it from its menu" >&2
        return 1
    fi
    deadline=$((SECONDS + QUIT_WAIT_SECONDS))
    while [ -n "$(installed_pids menubar)" ] && [ "${SECONDS}" -lt "${deadline}" ]; do
        sleep 1
    done
    if [ -n "$(installed_pids menubar)" ]; then
        echo "Downtimer did not quit within ${QUIT_WAIT_SECONDS}s" >&2
        return 1
    fi
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) Downtimer quit"
}
# What the app registered last, from its own record (AgentRegistration.lastRegisteredKey): Version
# or Path, empty when there is none. Read-only.
registered_build() {
    defaults export "${BUNDLE_ID}" - 2>/dev/null \
        | plutil -extract "LastRegisteredBuild.$1" raw - 2>/dev/null || true
}
# The installed agent plists' digests, to tell whether a swap changed them.
agent_digests() {
    (cd "$1/Contents/Library/LaunchAgents" 2>/dev/null && shasum -a 256 ./*.plist) || true
}
# Opens the installed copy and says what happens to the agents; warns and never fails the build.
# build.sh loads nothing with launchctl, because the app owns its registration: on launch
# AgentRegistration compares its CFBundleVersion and path with the last build it registered and,
# when either differs, unregisters and registers all four agents through SMAppService, which is
# what SMAppService asks for after the executable or a plist changes. Every build stamps a new
# CFBundleVersion, so opening it is the reload. Registration starts every agent (RunAtLoad), so
# the three checks run once then, and the copy opened here hands the icon to launchd's menubar copy
# and quits. When the stamp is the one already registered - BUILD_VERSION pinned, or two builds in
# one minute - an opened copy registers nothing and keeps the icon itself, outside launchd, so the
# menubar agent is kickstarted instead, as docs/deployment.md prefers; changed plists are then
# warned about, because nothing re-reads them.
relaunch_installed() {
    local registered_version registered_path
    registered_version="$(registered_build Version)"
    registered_path="$(registered_build Path)"
    if [ "${registered_version}" != "${BUILD_VERSION}" ] || [ "${registered_path}" != "${INSTALLED}" ]; then
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) agents: last registered ${registered_version:-nothing} at ${registered_path:-nowhere}, now ${BUILD_VERSION} at ${INSTALLED}; the app re-registers all four as it opens"
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) opening ${INSTALLED}"
        open "${INSTALLED}" \
            || { echo "WARNING: could not open ${INSTALLED}; it is installed, so open it by hand" >&2; RELAUNCH_FAILED=1; }
        return 0
    fi
    if [ "${PREVIOUS_AGENTS}" != "$(agent_digests "${INSTALLED}")" ]; then
        echo "WARNING: ${BUILD_VERSION} at ${INSTALLED} is already registered and the agent plists changed; the app will not re-register them, so rebuild without BUILD_VERSION" >&2
    else
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) agents: ${BUILD_VERSION} at ${INSTALLED} is already registered and its plists are unchanged"
    fi
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) starting the menubar agent ${MENUBAR_LABEL}"
    launchctl kickstart "gui/$(id -u)/${MENUBAR_LABEL}" \
        || { echo "WARNING: could not start ${MENUBAR_LABEL}; it is installed, so open ${INSTALLED} by hand" >&2; RELAUNCH_FAILED=1; }
    return 0
}
if [ -n "${INSTALL_DIR}" ]; then
    # Replaced only when it is ours: whatever else sits at that name was put there by somebody.
    if [ -e "${INSTALLED}" ]; then
        existing_id="$(/usr/bin/plutil -extract CFBundleIdentifier raw \
            "${INSTALLED}/Contents/Info.plist" 2>/dev/null || true)"
        if [ "${existing_id}" != "${BUNDLE_ID}" ]; then
            echo "FATAL: ${INSTALLED} is not ${BUNDLE_ID} (${existing_id:-unreadable})" >&2
            exit 1
        fi
    fi
    # With the relaunch on, a running copy is quit after the build instead (quit_installed_copy).
    if installed_copy_running; then
        if [ "${RELAUNCH}" != 1 ]; then
            echo "FATAL: Downtimer is running from ${INSTALLED}; quit it, or wait for its check" >&2
            exit 2
        fi
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) Downtimer is running from ${INSTALLED}; it is quit after the build"
    fi
fi

# An https URL with a host, and no character that would need escaping inside the Info.plist
# heredoc below (& < > and quotes) or that a URL cannot hold unencoded (whitespace).
FEED_URL_PATTERN='^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[^[:space:]&<>"'"'"']*)?$'
if [ -n "${UPDATE_FEED_URL}" ] && ! [[ "${UPDATE_FEED_URL}" =~ ${FEED_URL_PATTERN} ]]; then
    echo "FATAL: UPDATE_FEED_URL must be an https URL with no space, &, <, > or quote: ${UPDATE_FEED_URL}" >&2
    exit 3
fi

# The source fingerprint: what the commit id cannot say about an uncommitted tree. Computed
# without git by the same code tools/build_is_current.py runs, before anything compiles, so it
# describes the sources the binaries are built from. The per-file manifest goes into the bundle,
# so a later check can name which files changed since this build. Every tool here runs under
# PYTHON, the interpreter the suite tests them under; the digest is of file bytes either way.
SOURCE_MANIFEST="${BUILD_DIR}/source-manifest.json"
BUILD_TIME_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
mkdir -p "${BUILD_DIR}"
if ! SOURCE_FINGERPRINT="$("${PYTHON}" "${REPO_ROOT}/tools/source_fingerprint.py" \
        --root "${REPO_ROOT}" --manifest "${SOURCE_MANIFEST}")"; then
    echo "FATAL: could not fingerprint the sources; a build that cannot name them is not built" >&2
    exit 4
fi
echo "${BUILD_TIME_UTC} source fingerprint ${SOURCE_FINGERPRINT}"

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) building release binaries"
# Every warning is an error, as in run-tests.sh's gate: tools version 5.9 has no setting for it,
# so it is the compiler flag. -Xswiftc hands it to every target SwiftPM compiles, which is only
# this package's own, because Package.swift has no package dependencies
# (tests/test_swift_warnings.py). The bin path is asked with the same arguments as the build.
swift build --package-path "${REPO_ROOT}/app" -c release -Xswiftc -warnings-as-errors
RELEASE_BIN="$(swift build --package-path "${REPO_ROOT}/app" -c release -Xswiftc -warnings-as-errors --show-bin-path)"

BINARY="${RELEASE_BIN}/Downtimer"
[ -x "${BINARY}" ] || { echo "FATAL: no binary at ${BINARY}" >&2; exit 5; }

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) assembling ${APP_BUNDLE} ${SHORT_VERSION} ${BUILD_VERSION}"
rm -rf "${APP_BUNDLE}"
mkdir -p "${APP_BUNDLE}/Contents/MacOS" \
         "${APP_BUNDLE}/Contents/Helpers" \
         "${APP_BUNDLE}/Contents/Library/LaunchAgents" \
         "${APP_BUNDLE}/Contents/Resources/daemon" \
         "${APP_BUNDLE}/Contents/Resources/sidecar" \
         "${VENDOR_DIR}"
cp "${BINARY}" "${APP_BUNDLE}/Contents/MacOS/Downtimer"
# The same executable again, as the helper's. One binary keeps one code path for --run-checks: it
# finds the daemon in the outer bundle's Resources and reads the main bundle's preference domain
# when it is running as the helper (AppIdentity), and refuses to start a menubar there.
mkdir -p "${CHECKS_APP}/Contents/MacOS"
cp "${BINARY}" "${CHECKS_APP}/Contents/MacOS/${CHECKS_EXECUTABLE}"
# Contents/Helpers, not MacOS: only one executable is the app, and the daemon resolves this one
# relative to itself at Resources/daemon/../Helpers.
PROVENANCE_HELPER="${RELEASE_BIN}/downtimer-provenance"
[ -x "${PROVENANCE_HELPER}" ] || { echo "FATAL: no signing helper at ${PROVENANCE_HELPER}" >&2; exit 6; }
cp "${PROVENANCE_HELPER}" "${APP_BUNDLE}/Contents/Helpers/downtimer-provenance"
INVENTORY_HELPER="${RELEASE_BIN}/downtimer-inventory"
[ -x "${INVENTORY_HELPER}" ] || { echo "FATAL: no inventory helper at ${INVENTORY_HELPER}" >&2; exit 7; }
cp "${INVENTORY_HELPER}" "${APP_BUNDLE}/Contents/Helpers/downtimer-inventory"
# The String Catalog, which `swift build` compiles into SwiftPM's resource bundle.
# LocalizedStrings.bundle (Localization.swift) looks in Bundle.main.resourceURL first, so the
# bundle goes into Contents/Resources of both apps, since the checks helper runs the same binary.
# Without it every counted string reads "1 things", so its absence stops the build. The plural
# table is the check because it is what `swift build` always emits for this catalog.
RESOURCE_BUNDLE="${RELEASE_BIN}/Downtimer_Downtimer.bundle"
[ -f "${RESOURCE_BUNDLE}/Contents/Resources/en.lproj/Localizable.stringsdict" ] \
    || { echo "FATAL: no compiled String Catalog in ${RESOURCE_BUNDLE}" >&2; exit 8; }
mkdir -p "${CHECKS_APP}/Contents/Resources"
/usr/bin/ditto "${RESOURCE_BUNDLE}" "${APP_BUNDLE}/Contents/Resources/Downtimer_Downtimer.bundle"
/usr/bin/ditto "${RESOURCE_BUNDLE}" "${CHECKS_APP}/Contents/Resources/Downtimer_Downtimer.bundle"
cp "${REPO_ROOT}"/daemon/*.py "${APP_BUNDLE}/Contents/Resources/daemon/"
# The batch tool, beside the daemon rather than in it: the daemon changes nothing on disk, and this
# is the one program that does. It imports the daemon's modules from ../daemon, so the line the
# Resolutions window copies works against an installed copy.
cp "${REPO_ROOT}"/sidecar/*.py "${APP_BUNDLE}/Contents/Resources/sidecar/"
# The Resolutions window's (i) button renders a row's walkthrough from this copy of the tasks
# document, so the steps it shows are the ones the document says, sealed with everything else.
cp "${REPO_ROOT}/docs/common-downtime-tasks.md" "${APP_BUNDLE}/Contents/Resources/common-downtime-tasks.md"
# The Help book the status menu's *Help* opens, generated from the tasks document, work-mac.md and
# docs/help/ under PYTHON (standard library only) and indexed by /usr/bin/hiutil.
# Before the second fingerprint, because those documents are sources and a book made from an edit
# landing mid-build must fail that comparison too. Its version is the build stamp, because Help
# Viewer caches a book by identifier and version and would otherwise show the previous build's.
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) building the Help book"
if ! "${PYTHON}" "${REPO_ROOT}/tools/help_book.py" --root "${REPO_ROOT}" \
        --output "${APP_BUNDLE}/Contents/Resources/${HELP_BOOK_FOLDER}" --version "${BUILD_VERSION}"; then
    echo "FATAL: the Help book did not build; a bundle naming a book it lacks opens an empty Help" >&2
    exit 9
fi
# The Side Quests wheel weights its picks from the operator's ranking table. Parsed here rather
# than in the app so a table the parser cannot read stops the build, instead of shipping a wheel
# that quietly weights nothing.
if ! "${PYTHON}" "${REPO_ROOT}/tools/resolution_ranking.py" \
        "${REPO_ROOT}/docs/resolution-ranking.md" \
        "${APP_BUNDLE}/Contents/Resources/resolution-ranking.json"; then
    echo "FATAL: docs/resolution-ranking.md could not be parsed; fix the table it names" >&2
    exit 10
fi
# MIT asks that its notice travel with every copy, and the bundle is the copy people receive.
cp "${REPO_ROOT}/LICENSE" "${APP_BUNDLE}/Contents/Resources/LICENSE"
# Apache-2.0 asks that its license and the NOTICE travel with any redistribution, and thrift's
# wheel carries neither, unlike the osquery and future dist-info folders. The two files are from
# Apache Thrift's v0.24.0 tag, the version vendor-requirements.txt pins. A missing one fails the
# cp and stops the build under set -e, as the LICENSE copy above does, and
# tests/test_release_script.py fails the suite before that.
THIRD_PARTY_THRIFT="${APP_BUNDLE}/Contents/Resources/third-party/thrift"
mkdir -p "${THIRD_PARTY_THRIFT}"
cp "${REPO_ROOT}/third-party/thrift/LICENSE" "${REPO_ROOT}/third-party/thrift/NOTICE" "${THIRD_PARTY_THRIFT}/"
# Contents/Library/LaunchAgents is the location SMAppService reads, and the only one it reads:
# `agent(plistName:)` resolves its argument there and nowhere else. Sealed by the signature with
# everything else, which is most of why the agents moved in here - a plist under /Library is
# root-owned but unsigned, so an edited interval or a rewritten ProgramArguments is invisible.
cp "${REPO_ROOT}"/app/LaunchAgents/*.plist "${APP_BUNDLE}/Contents/Library/LaunchAgents/"
# The app icon, compiled from the Icon Composer document by actool into Assets.car (what macOS 26
# and later draws, in every appearance) and a .icns (what macOS 13 to 15 draws). The Info.plist
# keys are read from actool's partial Info.plist rather than written here, because actool decides
# them: an --app-icon naming no icon in the source exits 0, compiles nothing and writes an empty
# partial plist, so the keys and both files are checked before anything is accepted. Before the
# second fingerprint, because the .icon is a source. The checks app gets the same two files: for a
# scheduled check it is the app a folder-access prompt and Privacy & Security name, and an icon
# nobody recognizes beside a request for Documents is one people deny.
ICON_SOURCE="${REPO_ROOT}/app/Icon/${ICON_NAME}.icon"
ICON_PARTIAL_PLIST="${BUILD_DIR}/icon-partial-info.plist"
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) compiling the app icon"
rm -f "${ICON_PARTIAL_PLIST}"
if ! ACTOOL="$(xcrun --find actool 2>&1)"; then
    echo "FATAL: no actool, so no app icon; select an Xcode with xcode-select: ${ACTOOL}" >&2
    exit 11
fi
if ! ACTOOL_OUTPUT="$("${ACTOOL}" "${ICON_SOURCE}" --compile "${APP_BUNDLE}/Contents/Resources" \
        --output-format human-readable-text --notices --warnings --errors \
        --platform macosx --target-device mac --minimum-deployment-target 13.0 \
        --app-icon "${ICON_NAME}" --output-partial-info-plist "${ICON_PARTIAL_PLIST}" 2>&1)"; then
    echo "FATAL: actool could not compile ${ICON_SOURCE}:" >&2
    echo "${ACTOOL_OUTPUT}" >&2
    exit 11
fi
ICON_BUNDLE_NAME="$(plutil -extract CFBundleIconName raw "${ICON_PARTIAL_PLIST}" 2>/dev/null || true)"
ICON_FILE="$(plutil -extract CFBundleIconFile raw "${ICON_PARTIAL_PLIST}" 2>/dev/null || true)"
if [ -z "${ICON_BUNDLE_NAME}" ] || [ -z "${ICON_FILE}" ] \
        || [ ! -f "${APP_BUNDLE}/Contents/Resources/Assets.car" ] \
        || [ ! -f "${APP_BUNDLE}/Contents/Resources/${ICON_FILE}.icns" ]; then
    echo "FATAL: actool left no Assets.car, .icns or icon keys for ${ICON_NAME} in ${ICON_PARTIAL_PLIST}:" >&2
    echo "${ACTOOL_OUTPUT}" >&2
    exit 11
fi
cp "${APP_BUNDLE}/Contents/Resources/Assets.car" "${APP_BUNDLE}/Contents/Resources/${ICON_FILE}.icns" \
    "${CHECKS_APP}/Contents/Resources/"
# Asked again once every source is compiled or copied: an edit landing mid-build would put files
# in the bundle that the stamped fingerprint does not describe, and the check would then call a
# bundle current that is not.
FINGERPRINT_AFTER="$("${PYTHON}" "${REPO_ROOT}/tools/source_fingerprint.py" \
    --root "${REPO_ROOT}" || true)"
if [ "${FINGERPRINT_AFTER}" != "${SOURCE_FINGERPRINT}" ]; then
    echo "FATAL: the sources changed during the build (${SOURCE_FINGERPRINT} -> ${FINGERPRINT_AFTER:-unreadable}); rebuild" >&2
    exit 12
fi
cp "${SOURCE_MANIFEST}" "${APP_BUNDLE}/Contents/Resources/source-manifest.json"
# Vendor the osquery Thrift bindings into the bundle. Neither managed_python3 nor the system
# Python ships them, and requiring a venv on every machine is not deployable. --target keeps it
# to a plain directory the extensions add to sys.path, with no console scripts or dist-info
# entry points that would imply an installed package.
#
# Version- and hash-pinned in vendor-requirements.txt, and a failure here stops the build. This
# program reports on other people's supply chains; resolving `osquery` afresh on every build meant
# two builds of one commit could seal different third-party code inside one signature, and the
# swallowed exit status meant a bundle could ship with an empty vendor directory and say nothing.
# --require-hashes also forces every transitive dependency to be named in that file, so nothing
# arrives in the bundle that the repo did not choose.
#
# Cached per pin set and interpreter, so only the first build after a pin or interpreter change
# needs the network. The cache holds the tree pip installed - after the two removals below and
# before compileall - not wheels, because a cached wheelhouse cannot be installed offline with the
# hashes still checked: thrift lists no wheel for Python 3.15, so pip builds one from the sdist,
# that wheel matches no hash in the requirements file, and building the cached sdist again needs
# setuptools from the index for build isolation. The hashes are checked when the tree is fetched,
# and a cache hit copies exactly those bytes, so a hit and a miss seal the same vendored tree. The
# manifest beside the tree is its own file digests, compared on every hit: a tree that changed in
# the cache is fetched again rather than sealed.
#
# The key is the interpreter's cache tag and platform (cpython-315-macosx-10.15-universal2) and a
# digest of the requirement lines, comments and blank lines left out, so editing a pin or a hash
# misses and editing a comment does not. build-cache/ rather than build/: build/ is the directory
# a person clears out first, and this is the one build product that needs the network to recreate.
VENDOR_CACHE_ROOT="${REPO_ROOT}/build-cache/vendor"
VENDOR_LOG="${BUILD_DIR}/vendor-install.log"   # inside build/, so nothing is written outside the repo
if ! VENDOR_INTERPRETER="$("${PYTHON}" -c \
        'import sys, sysconfig; print(sys.implementation.cache_tag + "-" + sysconfig.get_platform())')"; then
    echo "FATAL: vendoring failed; ${PYTHON} could not name its cache tag and platform" >&2
    exit 13
fi
VENDOR_PINS_DIGEST="$(grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' \
    "${REPO_ROOT}/vendor-requirements.txt" | shasum -a 256 | cut -c1-16)"
VENDOR_KEY="${VENDOR_INTERPRETER}-${VENDOR_PINS_DIGEST}"
VENDOR_ENTRY="${VENDOR_CACHE_ROOT}/${VENDOR_KEY}"
# One sha256 line per file, sorted, so an added, removed or edited file changes the listing.
vendor_manifest() {
    (cd "$1" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256)
}
# The pins missing from a vendored tree, one "name version" per line. Read back out of the
# requirements file rather than repeated here, so there is one place to edit.
pins_missing() {
    local pinned_name pinned_version
    while read -r pinned_name pinned_version; do
        [ -d "$1/${pinned_name}-${pinned_version}.dist-info" ] || echo "${pinned_name} ${pinned_version}"
    done < <(sed -n 's/^\([A-Za-z0-9._-]*\)==\([0-9A-Za-z.]*\).*/\1 \2/p' \
        "${REPO_ROOT}/vendor-requirements.txt")
}
if [ -f "${VENDOR_ENTRY}/manifest.sha256" ] \
        && vendor_manifest "${VENDOR_ENTRY}/tree" 2>/dev/null | cmp -s - "${VENDOR_ENTRY}/manifest.sha256"; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) vendoring osquery bindings from ${VENDOR_ENTRY} (cached, no network)"
else
    if [ -e "${VENDOR_ENTRY}" ]; then
        echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ${VENDOR_ENTRY} does not match its manifest; fetching it again"
        rm -rf "${VENDOR_ENTRY}"
    fi
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) vendoring osquery bindings: nothing cached for ${VENDOR_KEY}, fetching from PyPI"
    VENDOR_PARTIAL="${VENDOR_CACHE_ROOT}/.${VENDOR_KEY}.partial.$$"
    rm -rf "${VENDOR_PARTIAL}"
    mkdir -p "${VENDOR_PARTIAL}"
    # --ignore-installed: otherwise pip skips whatever the build machine's interpreter already
    # has, and the bundle's contents would depend on where it was built.
    if ! "${PYTHON}" -m pip install --quiet --target "${VENDOR_PARTIAL}/tree" --no-compile \
            --require-hashes --ignore-installed \
            --requirement "${REPO_ROOT}/vendor-requirements.txt" >"${VENDOR_LOG}" 2>&1; then
        rm -rf "${VENDOR_PARTIAL}"
        echo "FATAL: vendoring failed and nothing is cached for this pin set and interpreter; see ${VENDOR_LOG}" >&2
        grep -v "^\[notice\]" "${VENDOR_LOG}" >&2 || true
        echo "The first build after a pin or interpreter change needs PyPI once, and fills" >&2
        echo "  ${VENDOR_ENTRY}" >&2
        echo "Rebuild with the network, or copy that directory, same name, from another checkout's build-cache/vendor/." >&2
        exit 13
    fi
    rm -f "${VENDOR_LOG}"
    rm -rf "${VENDOR_PARTIAL}/tree/bin" "${VENDOR_PARTIAL}/tree/"*.dist-info/RECORD
    # Checked before it is cached, so a tree missing a pin is never served from the cache.
    VENDOR_MISSING="$(pins_missing "${VENDOR_PARTIAL}/tree")"
    if [ -n "${VENDOR_MISSING}" ]; then
        rm -rf "${VENDOR_PARTIAL}"
        echo "FATAL: ${VENDOR_MISSING%%$'\n'*} is pinned but not vendored" >&2
        exit 14
    fi
    vendor_manifest "${VENDOR_PARTIAL}/tree" >"${VENDOR_PARTIAL}/manifest.sha256"
    # For a person reading the cache; the key, not this copy, is what a lookup compares.
    cp "${REPO_ROOT}/vendor-requirements.txt" "${VENDOR_PARTIAL}/vendor-requirements.txt"
    # A concurrent build may have filled it first; either copy is the same pins' tree.
    if [ -e "${VENDOR_ENTRY}" ]; then rm -rf "${VENDOR_PARTIAL}"; else mv "${VENDOR_PARTIAL}" "${VENDOR_ENTRY}"; fi
fi
/usr/bin/ditto "${VENDOR_ENTRY}/tree" "${VENDOR_DIR}"

# A pin is only worth having if the tree matches it, the copied tree included.
VENDOR_MISSING="$(pins_missing "${VENDOR_DIR}")"
if [ -n "${VENDOR_MISSING}" ]; then
    echo "FATAL: ${VENDOR_MISSING%%$'\n'*} is pinned but not vendored" >&2
    exit 14
fi

# Precompile with PEP 552 unchecked-hash invalidation. Without shipped bytecode, Python would
# try to write __pycache__ into these sealed directories on first import and invalidate the
# code signature; unchecked-hash means it uses the shipped .pyc without consulting source
# mtimes, which do not survive packaging anyway.
#
# Compiled in two passes rather than one, because the warnings belong to different people.
# `future`'s backports contain invalid escape sequences that 3.14 warns about on every build - 18
# lines of someone else's problem, pinned and hash-verified, which we cannot fix and would only
# learn to scroll past. Ours are suppressed for the vendor tree alone, so a SyntaxWarning in
# daemon/ still reaches the terminal instead of being silenced along with them.
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) precompiling bytecode (unchecked-hash)"
"${PYTHON}" -m compileall -q --invalidation-mode unchecked-hash \
    "${APP_BUNDLE}/Contents/Resources/daemon" "${APP_BUNDLE}/Contents/Resources/sidecar" >/dev/null
"${PYTHON}" -W ignore::SyntaxWarning -m compileall -q --invalidation-mode unchecked-hash \
    "${VENDOR_DIR}" >/dev/null

# The privacy prompts' wording, in both Info.plists. A prompt shows the strings of the app macOS
# holds responsible, and for a check run that is the helper: without them here, the first check to
# read ~/Documents would ask with no explanation, or not be allowed to ask at all.
USAGE_DESCRIPTIONS="$(cat <<'USAGE'
	<key>NSDesktopFolderUsageDescription</key>
	<string>Downtimer lists the applications macOS already knows about, including any kept on your Desktop, so it can tell you when software is installed somewhere its update checks do not cover. It reads an application's name, location and version. It does not read your files and it copies nothing.</string>
	<key>NSDocumentsFolderUsageDescription</key>
	<string>Downtimer checks whether the git repositories in your Documents folder are on their default branch, clean, and up to date with their remote, and it lists any applications kept there. It reads repository metadata and application versions, and git compares each working tree with its last commit. For each repository whose toolchain you choose to have checked, it reads .pre-commit-config.yaml and the programs its hooks run, and the pin audits read .pre-commit-config.yaml and .terraform.lock.hcl in the folders they search. To tell whether a remote has a copy of a commit only the reflog holds, it reads the changes of those commits and of the newer commits on the remote. Downtimer keeps the results, not the contents of your files.</string>
	<key>NSDownloadsFolderUsageDescription</key>
	<string>Downtimer lists the applications macOS already knows about, including any left in Downloads, because a downloaded copy that nobody moved is the one most likely to be an old version. It reads an application's name, location and version. It does not read your files and it copies nothing.</string>
	<key>NSNetworkVolumesUsageDescription</key>
	<string>Downtimer includes applications on mounted network volumes when it checks whether software is installed somewhere its update checks do not cover. It reads an application's name, location and version. It does not open your files, and it copies nothing off the share.</string>
	<key>NSRemovableVolumesUsageDescription</key>
	<string>Downtimer includes applications on mounted external disks when it checks whether software is installed somewhere its update checks do not cover. It reads an application's name, location and version. It does not open your files, and it copies nothing off the disk.</string>
USAGE
)"

cat > "${APP_BUNDLE}/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>en</string>
	<key>CFBundleExecutable</key>
	<string>Downtimer</string>
	<key>CFBundleHelpBookFolder</key>
	<string>${HELP_BOOK_FOLDER}</string>
	<key>CFBundleHelpBookName</key>
	<string>${HELP_BOOK_ID}</string>
	<key>CFBundleIconFile</key>
	<string>${ICON_FILE}</string>
	<key>CFBundleIconName</key>
	<string>${ICON_BUNDLE_NAME}</string>
	<key>CFBundleIdentifier</key>
	<string>${BUNDLE_ID}</string>
	<key>CFBundleName</key>
	<string>Downtimer</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>${SHORT_VERSION}</string>
	<key>CFBundleVersion</key>
	<string>${BUILD_VERSION}</string>
	<key>DowntimerBuildTimeUTC</key>
	<string>${BUILD_TIME_UTC}</string>
	<key>DowntimerSourceFingerprint</key>
	<string>${SOURCE_FINGERPRINT}</string>
	<key>DowntimerUpdatePublicEDKey</key>
	<string>${UPDATE_PUBLIC_KEY}</string>
	<key>DowntimerUpdateFeedURL</key>
	<string>${UPDATE_FEED_URL}</string>
	<key>LSMinimumSystemVersion</key>
	<string>13.0</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSHighResolutionCapable</key>
	<true/>
${USAGE_DESCRIPTIONS}
</dict>
</plist>
PLIST

# Background only: no Dock icon and no menu bar, which check mode never wants, while still a
# registered application once it sets its activation policy - which is what Secretive's tracer
# looks for. CFBundleName is the name it shows.
cat > "${CHECKS_APP}/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>en</string>
	<key>CFBundleExecutable</key>
	<string>${CHECKS_EXECUTABLE}</string>
	<key>CFBundleIconFile</key>
	<string>${ICON_FILE}</string>
	<key>CFBundleIconName</key>
	<string>${ICON_BUNDLE_NAME}</string>
	<key>CFBundleIdentifier</key>
	<string>${CHECKS_BUNDLE_ID}</string>
	<key>CFBundleName</key>
	<string>Downtimer Checks</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>${SHORT_VERSION}</string>
	<key>CFBundleVersion</key>
	<string>${BUILD_VERSION}</string>
	<key>LSMinimumSystemVersion</key>
	<string>13.0</string>
	<key>LSBackgroundOnly</key>
	<true/>
${USAGE_DESCRIPTIONS}
</dict>
</plist>
PLIST

# Fatal, not a warning. The signature is what seals the vendored bindings and the daemon scripts,
# it is what a TCC grant is recorded against, and the next step copies this bundle into the
# packaging payload - so a warning meant an unsigned tree could be packaged and installed as
# though it had been signed. The output is shown rather than discarded, since the reason is the
# only thing that makes a signing failure fixable.
#
# Ad-hoc is enough for Gatekeeper to run it locally and for the FS watcher to work, and it is
# what a rebuild loop should use: an ad-hoc signature has no stable identity, so every rebuild
# reads to macOS as a different program and the TCC answers are asked again. A Developer ID
# signature is what makes one answer last across versions, and what a PPPC profile can name.
#
# Nested code is signed first and the bundle last, because codesign seals a bundle by hashing
# what is inside it: signing the outside first and a helper afterwards leaves an outer seal that
# describes a tree that no longer exists. Five pieces of code are in here - the app, the checks
# app nested inside it, two helper tools and one vendored Python extension - and notarization
# rejects a bundle if any of them is unsigned or has a different identity. The checks app is
# signed as a bundle, after everything else nested and before the bundle that contains it.
NESTED_CODE=(
    "${APP_BUNDLE}/Contents/Resources/vendor/thrift/protocol/"*.so
    "${APP_BUNDLE}/Contents/Helpers/downtimer-provenance"
    "${APP_BUNDLE}/Contents/Helpers/downtimer-inventory"
    "${CHECKS_APP}"
)
if [ -z "${SIGNING_IDENTITY}" ]; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) ad-hoc signing"
    # Inside out here too: a nested app left unsigned fails the strict verify below.
    for object in "${NESTED_CODE[@]}" "${APP_BUNDLE}"; do
        if ! codesign --force --sign - --timestamp=none "${object}"; then
            echo "FATAL: codesign failed on ${object}; refusing to stage an unsealed bundle" >&2
            exit 15
        fi
    done
else
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) signing as ${SIGNING_IDENTITY}"
    # --options runtime is the hardened runtime, which notarization requires. --timestamp asks
    # Apple's timestamp server, so the signature keeps attesting to what was true when it was
    # made rather than expiring with the certificate - which is also the one step here that
    # needs the network, and the one that fails on a machine with no route to it.
    for object in "${NESTED_CODE[@]}" "${APP_BUNDLE}"; do
        [ -e "${object}" ] || { echo "FATAL: nothing to sign at ${object}" >&2; exit 15; }
        if ! codesign --force --sign "${SIGNING_IDENTITY}" --options runtime --timestamp \
                --generate-entitlement-der "${object}"; then
            echo "FATAL: codesign failed on ${object}; refusing to stage an unsealed bundle" >&2
            exit 15
        fi
    done
fi
# Verified rather than assumed: a seal codesign wrote and cannot read back covers nothing, and
# the failure would otherwise surface on the operator's machine at install time. --deep on the
# read side only: Apple deprecates it for *signing* and it remains the way to check that every
# nested object is sealed, which is exactly what the loop above has to get right.
if ! codesign --verify --deep --strict "${APP_BUNDLE}"; then
    echo "FATAL: the signature does not verify; refusing to stage ${APP_BUNDLE}" >&2
    exit 16
fi
# Printed because the two failure modes a release cares about are silent otherwise: a bundle
# that ended up ad-hoc when an identity was meant, and one signed by the wrong team.
codesign --display --verbose=2 "${APP_BUNDLE}" 2>&1 | grep -E "^(Authority|TeamIdentifier|Signature)" || true
# The checks app too: it is what launchd runs on a schedule and what a TCC grant for a check run is
# recorded against, so a mismatch here would surface as a prompt, not as a build failure.
echo "${CHECKS_APP_NAME}:"
codesign --display --verbose=2 "${CHECKS_APP}" 2>&1 | grep -E "^(Identifier|Authority|TeamIdentifier)" || true

# Stage into the packaging project, so `munkipkg packaging` or `swiftpkg packaging` needs no
# copying step of its own. The bundle is now the *whole* payload: the agents used to be tracked
# beside it under payload/Library/LaunchAgents and are sealed inside the app instead.
PAYLOAD_APPS="${REPO_ROOT}/packaging/payload/Applications"
mkdir -p "${PAYLOAD_APPS}"
rm -rf "${PAYLOAD_APPS}/Downtimer.app"
# -R rather than -a: ditto preserves the signature's extended attributes, and cp -a on a signed
# bundle is how a seal quietly stops verifying.
/usr/bin/ditto "${APP_BUNDLE}" "${PAYLOAD_APPS}/Downtimer.app"

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) built ${APP_BUNDLE}"
if [ -n "${INSTALL_DIR}" ]; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) installing ${INSTALLED}"
    mkdir -p "${INSTALL_DIR}"
    # Copied beside the destination and verified before the old bundle goes, so a failed copy
    # leaves the previous install exactly as it was.
    INSTALLING="${INSTALL_DIR}/.Downtimer.app.installing.$$"
    if ! /usr/bin/ditto "${APP_BUNDLE}" "${INSTALLING}" \
            || ! codesign --verify --deep --strict "${INSTALLING}"; then
        rm -rf "${INSTALLING}"
        echo "FATAL: the copy into ${INSTALL_DIR} did not verify; ${INSTALLED} is unchanged" >&2
        exit 17
    fi
    # Asked again here, as late as it can be: an agent can start a check run while the build is
    # going, and the menubar copy was left running for the relaunch to quit.
    if installed_copy_running; then
        if [ "${RELAUNCH}" != 1 ]; then
            rm -rf "${INSTALLING}"
            echo "FATAL: Downtimer started from ${INSTALLED} during the build; quit it and rebuild" >&2
            exit 2
        fi
        if ! quit_installed_copy; then
            rm -rf "${INSTALLING}"
            echo "FATAL: Downtimer is still running from ${INSTALLED}, so it was left as it was and nothing was installed; ${APP_BUNDLE} is built" >&2
            exit 2
        fi
    fi
    PREVIOUS_AGENTS="$(agent_digests "${INSTALLED}")"
    rm -rf "${INSTALLED}"
    mv "${INSTALLING}" "${INSTALLED}"
    # Before the relaunch, whose checks take the lock.
    release_checks_lock
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) installed ${INSTALLED}"
fi
# Last, so a relaunch that goes wrong cannot keep the build from finishing anything else.
RELAUNCH_FAILED=0
[ -n "${INSTALL_DIR}" ] && [ "${RELAUNCH}" = 1 ] && relaunch_installed

# The summary comes after the relaunch so it can say what happened, and leads with the two things
# that change what a person does next: whether the signature keeps privacy grants across builds,
# and whether the copy that is running is the one just built.
# Above the summary, because it is a reminder rather than a result: the walkthroughs are what a
# person using the app reads from each row's (i) button and the Help book, so they are worth
# reading again whenever a change alters what a row asks of them.
echo
echo "📖 The walkthroughs users read from (i) and the Help book, worth re-reading after a change:"
echo "   ${REPO_ROOT}/docs/common-downtime-tasks.md"
echo
echo "━━━ Downtimer ${SHORT_VERSION}, build ${BUILD_VERSION} ━━━"
if [ -n "${SIGNING_IDENTITY}" ]; then
    echo "  ✅ Signed as ${SIGNING_IDENTITY}: folder-access grants carry over to the next signed build"
else
    echo "  ⚠️  Ad-hoc signature: macOS asks for folder access again after every build."
    echo "      Set SIGNING_IDENTITY to a Developer ID Application identity to keep the grants."
fi
if [ -z "${INSTALL_DIR}" ]; then
    echo "  ℹ️  Not installed (INSTALL_DIR is empty); the build is ${APP_BUNDLE}"
elif [ "${RELAUNCH}" != 1 ]; then
    echo "  ✅ Installed ${INSTALLED}"
    echo "  👉 Open it once so it registers its four agents"
elif [ "${RELAUNCH_FAILED}" = 1 ]; then
    echo "  ✅ Installed ${INSTALLED}"
    echo "  ❌ The relaunch failed (warning above): open it by hand so it registers its agents"
else
    echo "  ✅ Installed and relaunched ${INSTALLED}; its agents follow the new build"
fi
# Two bundles with one identifier, and nothing here establishes which of them the agents run
# from, so the other copy is named rather than left to be found.
if [ -n "${INSTALL_DIR}" ] && [ "${INSTALL_DIR}" != "/Applications" ] \
        && [ -e /Applications/Downtimer.app ]; then
    echo "  ⚠️  /Applications/Downtimer.app is also installed: remove it so only one copy registers"
fi
echo
echo "Next, if you want them:"
echo "  📦 Package it:  munkipkg packaging   (or: swiftpkg packaging)"
echo "     payload/ holds only Applications/Downtimer.app: no scripts, no plists, no config file,"
echo "     because the agents ship inside the bundle and settings come from the preference domain"
if [ -n "${INSTALL_DIR}" ]; then
    # Read-only, and the same code that computed the stamp, run by its own shebang.
    echo "  🔍 Later, is the installed copy still built from the tree?"
    echo "     \"${REPO_ROOT}/tools/build_is_current.py\""
    # The memory growth check samples the running copy until Ctrl-C and launches nothing.
    echo "  📈 Watch its memory and live view counts, Ctrl-C for the verdict:"
    echo "     open \"${INSTALLED}\" && ${PYTHON} \"${REPO_ROOT}/tools/memory_growth_check.py\""
fi
exit 0
