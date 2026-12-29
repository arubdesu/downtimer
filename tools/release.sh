#!/bin/bash
# The operator's release: build signed, notarize and staple the app, zip it, optionally wrap it in
# a notarized disk image for automated downloads, put it in a notarized installer package for a
# person's first download, sign the zip into the update feed (index.xml), and upload the archives
# under releases/<version>/<build>/ to the nightly R2 bucket; then tag the commit that was built
# v<version>-<build> on GitHub, through gh's API, and create its GitHub release with the archives
# attached; then upload the disk image and the package again as the stable Downtimer.dmg and
# Downtimer.pkg, the releases/latest.json pointer, and the feed last. Run by hand and by nothing else: no
# check, agent or test runs the upload half. Every upload, the tag and the release are printed
# in full and wait for Return. docs/build-and-delivery.md, "Publishing an update", has the control flow and the exit codes.
#
#   BUILD_VERSION=20270102.0900 SIGNING_IDENTITY="Developer ID Application: …" \
#       NOTARY_PROFILE=downtimer UPDATE_KEY_FILE=~/keys/downtimer-ed25519 tools/release.sh
#   tools/release.sh --dry-run        # ad hoc, no notarization, no upload
set -euo pipefail

usage() {
    cat <<'USAGE'
usage: tools/release.sh [--dry-run | --local] [--no-dmg] [--help]

Builds, notarizes and staples Downtimer.app, zips it as Downtimer-<version>-<build>.zip, wraps
it in a notarized Downtimer-<version>-<build>.dmg for automated downloads and a notarized
Downtimer-<version>-<build>.pkg for a person's first download (Installer offers the person's
own ~/Applications or every account's /Applications, on Apple silicon only), signs the zip into
index.xml (keeping the live feed's earlier entries), writes releases/latest.json naming all
three, then prints each step and runs it after Return: the zip, the dmg and the pkg uploaded
under releases/<version>/<build>/; the annotated tag v<version>-<build> on the commit it built,
made through GitHub's API (gh api, never git push); gh release create for it with the pkg, the
dmg and the zip attached and the notes taken from the CHANGELOG.md section that names the build,
a prerelease while the version is below 1.0 or has a SemVer prerelease suffix, such as
1.0.0-rc.1; then the same dmg and pkg again as Downtimer.dmg and Downtimer.pkg (the splash page
at downtimer.jp.net links them, cached for 300 seconds), releases/latest.json, and index.xml
last, so whoever reads the pointer or the feed finds the build and its GitHub release whole.

  --dry-run   everything up to the uploads, with an ad hoc build, no notarization, a throwaway
              update key unless UPDATE_KEY_FILE is set, the checks below reported rather than
              refused, and the uploads, the tag and the release printed but not run
  --local     a signed, notarized and stapled build, its zip, dmg and pkg in build/release, and
              nothing else: no feed, upload, tag or GitHub release, none of the checks
              for them, and a dirty tree allowed (marked -mod); for test builds
  --no-dmg    no disk image, so no second notarization round and no Downtimer.dmg upload;
              latest.json names no dmg, the feed never names one, and the GitHub release
              has the pkg and the zip
  --help      this text

Run it from inside the downtimer checkout. It refuses a directory with a wrangler config in it
or above it, and a dirty tree unless ALLOW_DIRTY=1 with --dry-run (--local allows one anyway).
Before anything is built, a release also refuses a gh that is missing, not logged in to
github.com or without push access to the repository, a commit GitHub's main does not contain,
a tag of the release's name on GitHub, a build whose zip is already on the update host, and a
build no CHANGELOG.md bullet names. A dry run reports each of these and carries on. git never
fetches or pushes; GitHub answers through gh. After the first upload's Return, a release writes
build/release/recovery.txt, the commands that finish it by hand should it stop, and no run starts
while that file is there. Every FATAL line names its exit code, since a pipe
through tee hides it.

The package's identifier, version, minimum macOS, title and Developer ID Installer identity are
packaging/build-info.plist's, the munkipkg project's own, and its version must be build.sh's.

Settings, from the environment:
  SIGNING_IDENTITY   Developer ID Application identity (required unless --dry-run)
  NOTARY_PROFILE     notarytool keychain profile (required unless --dry-run)
  UPDATE_KEY_FILE    Ed25519 private key file for release_feed.py (required unless --dry-run)
  UPDATE_PUBLIC_KEY  optional; must match UPDATE_KEY_FILE's public half when set
  RELEASE_BUCKET     R2 bucket (default: downtimer-uwotm8s, the nightly channel)
  RELEASE_DOMAIN     the bucket's custom domain (default: upd8s.downtimer.jp.net)
  WRANGLER           the wrangler executable (default: workers/latest-redirect's pinned copy,
                     installed by npm ci there)
  PYTHON             interpreter for release_feed.py (default: /usr/local/bin/managed_python3)
  ALLOW_DIRTY        1 to let --dry-run build a tree with uncommitted changes (marked -mod);
                     refused for a release
  BUILD_VERSION      the build number, YYYYMMDD.HHMM, handed to build.sh (default: the UTC time);
                     the CHANGELOG.md section names it, so a release sets it
USAGE
}

# Fatal exits, ascending in the order the run can first reach them. 64 (sysexits' EX_USAGE) is
# outside the ladder because nothing has been attempted. tests/test_release_script.py holds these
# contiguous and docs/build-and-delivery.md's table equal to them.
EXIT_OUTSIDE_REPO=1
EXIT_WRANGLER_CONFIG=2
EXIT_DIRTY_TREE=3
EXIT_SETTING_MISSING=4
EXIT_NO_WRANGLER=5
EXIT_RELEASE_NAME=6
EXIT_NO_GH=7
EXIT_NOT_ON_MAIN=8
EXIT_TAG_EXISTS=9
EXIT_PUBLISHED=10
EXIT_NO_NOTES=11
EXIT_RELEASE_SETUP=12
EXIT_KEY=13
EXIT_BUILD=14
EXIT_BUILT_APP=15
EXIT_ZIP=16
EXIT_APP_SUBMIT=17
EXIT_APP_NOT_ACCEPTED=18
EXIT_APP_STAPLE=19
EXIT_APP_VALIDATE=20
EXIT_APP_GATEKEEPER=21
EXIT_RELEASE_ZIP=22
EXIT_DMG_CREATE=23
EXIT_DMG_VERIFY=24
EXIT_DMG_SIGN=25
EXIT_DMG_SUBMIT=26
EXIT_DMG_NOT_ACCEPTED=27
EXIT_DMG_STAPLE=28
EXIT_DMG_VALIDATE=29
EXIT_DMG_GATEKEEPER=30
EXIT_PKG_CREATE=31
EXIT_PKG_SIGN=32
EXIT_PKG_SUBMIT=33
EXIT_PKG_NOT_ACCEPTED=34
EXIT_PKG_STAPLE=35
EXIT_PKG_VALIDATE=36
EXIT_PKG_GATEKEEPER=37
EXIT_FEED_FETCH=38
EXIT_FEED_EMPTY=39
EXIT_FEED_STATUS=40
EXIT_FEED_WRITE=41
EXIT_POINTER_WRITE=42
EXIT_UPLOAD_ZIP=43
EXIT_UPLOAD_DMG=44
EXIT_UPLOAD_PKG=45
EXIT_TAG_CREATE=46
EXIT_TAG_VERIFY=47
EXIT_GITHUB_RELEASE=48
EXIT_UPLOAD_DMG_ALIAS=49
EXIT_UPLOAD_PKG_ALIAS=50
EXIT_UPLOAD_POINTER=51
EXIT_UPLOAD_FEED=52
EXIT_USAGE=64

DRY_RUN=0
LOCAL=0
DMG=1
for argument in "$@"; do
    case "${argument}" in
        --dry-run) DRY_RUN=1 ;;
        --local) LOCAL=1 ;;
        --no-dmg) DMG=0 ;;
        -h | --help) usage; exit 0 ;;
        *) usage >&2; exit "${EXIT_USAGE}" ;;
    esac
done
# A dry run is ad hoc and --local is signed, so they cannot be one run.
[ "${DRY_RUN}" = 1 ] && [ "${LOCAL}" = 1 ] && { usage >&2; exit "${EXIT_USAGE}"; }
# What this run publishes: a release does, a dry run prints what it would, --local stops first.
PUBLISH=1
[ "${DRY_RUN}" = 1 ] || [ "${LOCAL}" = 1 ] && PUBLISH=0

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
RELEASE_DIR="${REPO_ROOT}/build/release"
APP="${REPO_ROOT}/build/Downtimer.app"
# The nightly channel. Stable will be its own bucket on updates.downtimer.jp.net, and a build
# reads one feed, so a release goes to one channel at a time.
RELEASE_BUCKET="${RELEASE_BUCKET:-downtimer-uwotm8s}"
RELEASE_DOMAIN="${RELEASE_DOMAIN:-upd8s.downtimer.jp.net}"
FEED_NAME="index.xml"
FEED_URL="https://${RELEASE_DOMAIN}/${FEED_NAME}"
# WRANGLER, the wrangler executable. Unset, it is the copy npm ci installs in workers/latest-redirect
# at the version its package-lock.json pins, since a wrangler found on PATH could be any version.
# It runs from build/release, and no directory from there up holds a wrangler config: the Worker's
# wrangler.jsonc is in workers/latest-redirect, beside that path and not above it.
WRANGLER="${WRANGLER:-${REPO_ROOT}/workers/latest-redirect/node_modules/.bin/wrangler}"
PYTHON="${PYTHON:-/usr/local/bin/managed_python3}"
SIGNING_IDENTITY="${SIGNING_IDENTITY:-}"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"
UPDATE_KEY_FILE="${UPDATE_KEY_FILE:-}"
UPDATE_PUBLIC_KEY="${UPDATE_PUBLIC_KEY:-}"
ALLOW_DIRTY="${ALLOW_DIRTY:-0}"
# The build number, chosen here rather than by build.sh so the tag and the CHANGELOG.md section
# can name it before anything is built; build.sh's own default, the UTC time.
BUILD_VERSION="${BUILD_VERSION:-$(date -u +%Y%m%d.%H%M)}"
# Each release is also a tag on the commit that was built and a GitHub release of that tag. The
# commit, the tag and the push access are asked of GitHub through gh, which uses its own token:
# git would ask origin with the operator's git credentials, and a fetch can prompt for them, so
# the script never runs one.
GITHUB_REPO="arubdesu/downtimer"
GITHUB_HOST="github.com"
# Every gh call goes to github.com, whatever GH_HOST the operator's shell has, and none prompts:
# a prompt from a gh call whose output is captured would wait unseen.
export GH_HOST="${GITHUB_HOST}"
export GH_PROMPT_DISABLED=1
# A token in the operator's environment is the one gh would use, GH_TOKEN before GITHUB_TOKEN; it
# is kept for gh alone and unset, with the enterprise ones, so build.sh, git, pip, notarytool and
# wrangler never see a token.
# Under bash -x, every line that reads, holds or passes a token runs between quiet and loud, which
# turn xtrace off and back to what the caller had, so a traced run piped to tee never writes it.
# A depth count lets one quiet region call a function with its own.
XTRACE_DEPTH=0
XTRACE_WAS=""
quiet() {
    [ "${XTRACE_DEPTH}" != 0 ] || XTRACE_WAS="${-//[^x]/}"
    XTRACE_DEPTH=$((XTRACE_DEPTH + 1))
    set +x
}
loud() {
    XTRACE_DEPTH=$((XTRACE_DEPTH - 1))
    [ "${XTRACE_DEPTH}" != 0 ] || [ -z "${XTRACE_WAS}" ] || set -x
}
quiet
INHERITED_GH_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
INHERITED_GH_TOKEN_NAME=""
[ -z "${GH_TOKEN:-}" ] || INHERITED_GH_TOKEN_NAME=GH_TOKEN
[ -n "${INHERITED_GH_TOKEN_NAME}" ] || [ -z "${GITHUB_TOKEN:-}" ] || INHERITED_GH_TOKEN_NAME=GITHUB_TOKEN
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
INHERITED=0
[ -z "${INHERITED_GH_TOKEN}" ] || INHERITED=1
loud
# git replace can make HEAD's tree look like another one, so a checkout that differs from the commit
# reads as clean; every git call here, and build.sh's, reads the objects as they are.
export GIT_NO_REPLACE_OBJECTS=1
# A partial clone fetches a missing object on demand, from origin, during git show or git status;
# with this a missing object fails the check that needed it instead.
export GIT_NO_LAZY_FETCH=1
# An archive's name never changes meaning, so it is cached for a year. The feed changes with
# every release and is the one object a client must see fresh.
ARCHIVE_CACHE="max-age=31536000, immutable"
FEED_CACHE="max-age=300"
# Each release's archives live under releases/<version>/<build>/, a folder that never changes
# once written, so one build can be listed and removed as a unit. The pointer names the newest
# release's archives, for the redirect in workers/latest-redirect; it changes with every release,
# so it is cached like the feed, and the Worker reads it through its bucket binding, uncached.
RELEASES_PREFIX="releases"
POINTER_NAME="latest.json"
POINTER_OBJECT="${RELEASES_PREFIX}/${POINTER_NAME}"
POINTER_CACHE="max-age=300"
# The splash page's downloads, the newest disk image and package under names that never change, so
# a release never redeploys the page. Their content changes with every release, so they are cached
# like the feed. workers/latest-redirect answers the same names under releases/latest/ from the
# pointer, and these copies stay until that Worker has a route and the page links it.
DMG_ALIAS_NAME="Downtimer.dmg"
PKG_ALIAS_NAME="Downtimer.pkg"
ALIAS_CACHE="max-age=300"

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
# The code is in the text too: through `| tee`, the shell's $? is tee's. Once the recovery file is
# written, just before the first upload, every stop names it and the commit that was built, since
# from then on the release is finished by hand rather than run again.
RECOVERY_FILE=""
fatal() {
    local recovery=""
    [ -z "${RECOVERY_FILE}" ] \
        || recovery=" [built commit ${COMMIT}; the commands that finish this release are in ${RECOVERY_FILE}, and docs/releasing.md, \"If the run stops after its first upload\", says which to run]"
    echo "FATAL (exit $1): $2${recovery}" >&2
    exit "$1"
}
# A check that stops a release and that a dry run reports and carries on past, so one dry run
# lists everything a release would still refuse.
refuse() {
    if [ "${DRY_RUN}" = 1 ]; then
        echo "$(stamp) dry run: a release would stop here with exit $1: $2" >&2
    else
        fatal "$1" "$2"
    fi
}
# Return alone goes ahead. Anything typed before it, spaces included, end of input (Ctrl-D) or Ctrl-C stops the
# run with the step's own code, with nothing done for that step. The INT trap stays set after
# Return, through the step's checks, until the step sets its own for its operation, so a Ctrl-C
# between the two still stops with the step's code and its FATAL line. The prompt is
# printed by the script rather than by read -p, which prints nothing unless input is a terminal.
confirm() {
    local prompt="$1" failure="$2" refusal="$3" answer="" quoted_refusal
    # The trap outlives this function, so it holds the code and message themselves, quoted.
    printf -v quoted_refusal '%q' "${refusal}"
    trap "echo >&2; fatal ${failure} ${quoted_refusal}" INT
    printf '%s' "${prompt}" >&2
    if ! IFS= read -r answer; then
        trap - INT
        echo >&2
        fatal "${failure}" "${refusal}"
    fi
    [ -z "${answer}" ] || fatal "${failure}" "${refusal} (answered '${answer}'; only Return goes ahead)"
    # After Return, a Ctrl-C during the step's checks is no refusal: it says so, and what is done.
    printf -v quoted_refusal '%q' "interrupted after Return, before ${refusal#no confirmation for }"
    trap "echo >&2; fatal ${failure} ${quoted_refusal}" INT
}

# Wrangler reads the nearest wrangler.toml, wrangler.json or wrangler.jsonc from its working
# directory upward and may write to it, so one above this checkout would make an upload edit
# another project's config. Checked from the working directory and from build/release, where
# wrangler runs.
wrangler_config_above() {
    local directory="$1" name
    while :; do
        for name in wrangler.toml wrangler.json wrangler.jsonc; do
            [ -e "${directory}/${name}" ] && { echo "${directory}/${name}"; return 0; }
        done
        [ "${directory}" = "/" ] && return 1
        directory="$(dirname "${directory}")"
    done
}

WORKING_DIRECTORY="$(pwd -P)"
case "${WORKING_DIRECTORY}/" in
    "${REPO_ROOT}/"*) ;;
    *) fatal "${EXIT_OUTSIDE_REPO}" "run this from inside ${REPO_ROOT}, not ${WORKING_DIRECTORY}" ;;
esac
for start in "${WORKING_DIRECTORY}" "${RELEASE_DIR}"; do
    if found="$(wrangler_config_above "${start}")"; then
        fatal "${EXIT_WRANGLER_CONFIG}" "${found} is a wrangler config wrangler would read; run from a directory with none in it or above it"
    fi
done
# build.sh marks a dirty tree's version -mod, which names a commit that does not contain the
# build, so a release, whose tag names that commit, never builds one: ALLOW_DIRTY=1 is refused for
# a release outright, and is for a dry run. --local publishes nothing, so it builds any tree.
# "Could not tell" is refused as well, since it is not "clean".
if [ "${PUBLISH}" = 1 ] && [ "${ALLOW_DIRTY}" = 1 ]; then
    fatal "${EXIT_DIRTY_TREE}" "ALLOW_DIRTY=1 is for --dry-run; a release builds a clean tree, and --local builds any"
fi
# --untracked-files=all, so status.showUntrackedFiles=no in the operator's config hides nothing, and
# --work-tree, so a core.worktree in the repository's config never points the check at another
# folder than the one build.sh copies from.
if ! TREE_STATE="$(git -C "${REPO_ROOT}" --work-tree="${REPO_ROOT}" status --porcelain --untracked-files=all 2>&1)"; then
    fatal "${EXIT_DIRTY_TREE}" "could not read the tree's state: ${TREE_STATE}"
fi
if [ -n "${TREE_STATE}" ] && [ "${ALLOW_DIRTY}" != 1 ] && [ "${LOCAL}" != 1 ]; then
    echo "${TREE_STATE}" >&2
    fatal "${EXIT_DIRTY_TREE}" "the tree has uncommitted changes, so the build would be -mod; commit, or use --dry-run with ALLOW_DIRTY=1, or --local"
fi
# git status says nothing about a path marked assume-unchanged (a lowercase letter in ls-files -v)
# or skip-worktree (S), whose file can differ from the commit unseen, nor about an untracked file
# that .gitignore or .git/info/exclude hides, which build.sh copies all the same when it matches
# one of its globs (daemon/*.py, for one). So a release refuses both, here and after the build.
# Each sets HIDDEN to what it found; 0 for nothing, 1 for something, 2 when it could not tell.
hidden_paths() {
    HIDDEN="$(git -C "${REPO_ROOT}" --work-tree="${REPO_ROOT}" ls-files -v 2>&1)" || return 2
    HIDDEN="$(printf '%s\n' "${HIDDEN}" | grep -E '^([a-z]|S) ' || true)"
    [ -z "${HIDDEN}" ]
}
# The files the build reads, as tools/source_fingerprint.py lists them whatever .gitignore says,
# that the commit does not have, and those the commit has as symlinks (mode 120000): build.sh
# copies a symlink's target, whose bytes git status never compares. A symlink in the checkout alone
# is a change git status shows, or, under a linked folder, a path the commit does not have.
bundled_outside() {
    local listed tracked links
    listed="$("${PYTHON}" "${REPO_ROOT}/tools/source_fingerprint.py" --root "${REPO_ROOT}" --list 2>&1)" \
        || { HIDDEN="${listed}"; return 2; }
    tracked="$(git -C "${REPO_ROOT}" ls-tree -r -z --name-only "$1" 2>&1 | tr '\0' '\n')" \
        || { HIDDEN="${tracked}"; return 2; }
    links="$(git -C "${REPO_ROOT}" ls-tree -r -z "$1" 2>&1 | tr '\0' '\n')" \
        || { HIDDEN="${links}"; return 2; }
    # The paths of the commit's symlinks: mode, type and sha, a tab, then the path.
    links="$(printf '%s\n' "${links}" | awk '$1 == "120000" { sub(/^[^\t]*\t/, ""); print }')"
    HIDDEN="$(comm -23 <(printf '%s\n' "${listed}" | LC_ALL=C sort) <(printf '%s\n' "${tracked}" | LC_ALL=C sort) \
        | grep -v '^$' || true)"
    HIDDEN+=$'\n'"$(comm -12 <(printf '%s\n' "${listed}" | LC_ALL=C sort) <(printf '%s\n' "${links}" | LC_ALL=C sort) \
        | grep -v '^$' | sed 's/^/(a symlink) /' || true)"
    HIDDEN="$(printf '%s\n' "${HIDDEN}" | grep -v '^$' | LC_ALL=C sort -u || true)"
    [ -z "${HIDDEN}" ]
}
if [ "${PUBLISH}" = 1 ]; then
    hidden_paths && found=0 || found=$?
    [ "${found}" != 2 ] || fatal "${EXIT_DIRTY_TREE}" "could not list the tree's files: ${HIDDEN}"
    if [ "${found}" = 1 ]; then
        echo "${HIDDEN}" >&2
        fatal "${EXIT_DIRTY_TREE}" "paths marked assume-unchanged or skip-worktree can differ from the commit unseen; clear them with git update-index --no-assume-unchanged or --no-skip-worktree"
    fi
    bundled_outside HEAD && found=0 || found=$?
    [ "${found}" != 2 ] || fatal "${EXIT_DIRTY_TREE}" "could not list the files the build reads: ${HIDDEN}"
    if [ "${found}" = 1 ]; then
        echo "${HIDDEN}" >&2
        fatal "${EXIT_DIRTY_TREE}" "the build would read these files, which the commit does not have (ignored, so git status does not show them), or which are symlinks, whose targets git status never compares; move them out of the checkout, commit them, or replace a symlink with its file"
    fi
fi
if [ "${DRY_RUN}" != 1 ]; then
    for setting in SIGNING_IDENTITY NOTARY_PROFILE UPDATE_KEY_FILE; do
        [ -n "${!setting}" ] || fatal "${EXIT_SETTING_MISSING}" "${setting} is unset; --help lists the settings"
    done
fi
if [ "${PUBLISH}" = 1 ]; then
    # Checked before the build, so a missing wrangler costs nothing and never strands a
    # notarized build with nowhere to go.
    [ -x "${WRANGLER}" ] || fatal "${EXIT_NO_WRANGLER}" "no wrangler at ${WRANGLER}; run npm ci in workers/latest-redirect, or set WRANGLER"
fi
if [ "${LOCAL}" != 1 ]; then
    # The pin against npm's latest wrangler, as a note that never stops a run: an update is a
    # change to package.json and the lockfile, made on purpose and tested, never made here.
    # npm missing or unanswered is said and skipped, and the timeout keeps an unreachable
    # registry from holding the run.
    WRANGLER_PIN="$(sed -n 's/^ *"wrangler": "\([^"]*\)".*/\1/p' "${REPO_ROOT}/workers/latest-redirect/package.json" 2>/dev/null | head -1)" || WRANGLER_PIN=""
    WRANGLER_LATEST=""
    if [ -n "${WRANGLER_PIN}" ] && command -v npm >/dev/null 2>&1; then
        WRANGLER_LATEST="$(npm view wrangler version --fetch-timeout=10000 --fetch-retries=0 2>/dev/null | tail -1)" || WRANGLER_LATEST=""
    fi
    if [ -z "${WRANGLER_PIN}" ]; then
        echo "$(stamp) note: no wrangler pin in workers/latest-redirect/package.json" >&2
    elif [ -z "${WRANGLER_LATEST}" ]; then
        echo "$(stamp) note: could not ask npm for wrangler's latest version; the pin is ${WRANGLER_PIN}" >&2
    elif [ "${WRANGLER_LATEST}" != "${WRANGLER_PIN}" ]; then
        echo "$(stamp) note: wrangler ${WRANGLER_PIN} is pinned and npm's latest is ${WRANGLER_LATEST}; to update, run (cd workers/latest-redirect && npm install --save-dev --save-exact wrangler@${WRANGLER_LATEST}), then the tests, then commit" >&2
    else
        echo "$(stamp) wrangler ${WRANGLER_PIN} is pinned, npm's latest"
    fi
fi

# The release's name, known before anything is built: the version is build.sh's APP_VERSION line,
# the build number is BUILD_VERSION, handed to build.sh below, and the bundle is held to both once
# it is built. Each becomes a folder name in an object key and a string in latest.json, which is
# written with printf, so anything but letters, digits, '.', '_' and '-' is refused: a '/' would
# nest the folder, and a quote would break the pointer. The tag must also be a ref name git takes.
VERSION="$(sed -n 's/^APP_VERSION="\([^"]*\)".*/\1/p' "${REPO_ROOT}/build.sh")"
BUILD="${BUILD_VERSION}"
[[ "${VERSION}" =~ ^[A-Za-z0-9._-]+$ ]] \
    || fatal "${EXIT_RELEASE_NAME}" "build.sh's APP_VERSION line names no single version of letters, digits, '.', '_' and '-' ('${VERSION}')"
# YYYYMMDD.HHMM, as build.sh makes it: the updater orders builds by their period-separated
# integers, so any other shape could sort wrong against the builds already in the feed.
[[ "${BUILD}" =~ ^[0-9]{8}\.[0-9]{4}$ ]] \
    || fatal "${EXIT_RELEASE_NAME}" "BUILD_VERSION '${BUILD}' is not YYYYMMDD.HHMM, the shape the updater orders"
TAG="v${VERSION}-${BUILD}"
git check-ref-format "refs/tags/${TAG}" \
    || fatal "${EXIT_RELEASE_NAME}" "${TAG} is not a tag name git takes; check APP_VERSION and BUILD_VERSION"
RELEASE_NAME="Downtimer-${VERSION}-${BUILD}"
RELEASE_FOLDER="${RELEASES_PREFIX}/${VERSION}/${BUILD}"
ZIP_OBJECT="${RELEASE_FOLDER}/${RELEASE_NAME}.zip"
DMG_OBJECT="${RELEASE_FOLDER}/${RELEASE_NAME}.dmg"
PKG_OBJECT="${RELEASE_FOLDER}/${RELEASE_NAME}.pkg"
# The package's settings, read from the munkipkg project rather than repeated here, so a package
# munkipkg or swiftpkg builds and this one install the same receipt. build-info.plist's version is
# build.sh's, as tools/docs_audit.py also holds it; the release's package and its receipt are
# <version>.<build>, such as 0.1.0.20261226.0149, so receipts order nightlies of one version as
# CFBundleVersion does.
PKG_INFO="${REPO_ROOT}/packaging/build-info.plist"
package_value() { plutil -extract "$1" raw -o - "${PKG_INFO}" 2>/dev/null || true; }
PKG_IDENTIFIER="$(package_value identifier)"
PKG_INFO_VERSION="$(package_value version)"
PKG_MIN_OS="$(package_value min-os-version)"
PKG_TITLE="$(package_value title)"
INSTALLER_IDENTITY="$(package_value signing_info.identity)"
for setting in PKG_IDENTIFIER PKG_MIN_OS PKG_TITLE INSTALLER_IDENTITY; do
    [ -n "${!setting}" ] \
        || fatal "${EXIT_RELEASE_NAME}" "${PKG_INFO} names no ${setting#PKG_}; the package is built from its identifier, min-os-version, title and signing_info identity"
done
[ "${PKG_INFO_VERSION}" = "${VERSION}" ] \
    || fatal "${EXIT_RELEASE_NAME}" "${PKG_INFO}'s version is '${PKG_INFO_VERSION}', not build.sh's ${VERSION}"
PKG_VERSION="${VERSION}.${BUILD}"
NOTES="${RELEASE_DIR}/release-notes.md"

# The commit the build comes from, which the tag will name, and the checks that would otherwise
# stop the release after its uploads, all asked of GitHub through gh: that gh can create the
# tag and the release, that GitHub's main contains the commit, that no tag has the release's
# name, that the update host has no archive of this build, and that CHANGELOG.md has its notes.
# --local publishes nothing, so it asks none of this.
COMMIT="$(git -C "${REPO_ROOT}" rev-parse --verify --quiet 'HEAD^{commit}' || true)"
# The commit id build.sh stamps into the version, by the same command it uses.
COMMIT_ID=""
[ -z "${COMMIT}" ] || COMMIT_ID="$(git -C "${REPO_ROOT}" rev-parse --short=8 "${COMMIT}" 2>/dev/null || true)"
# gh api's answer on stdout in GH_ANSWER, or when it fails, its error from stderr; 0 for an answer,
# 1 for GitHub's 404, 2 for anything else, which says nothing about the question. stderr is kept
# apart, so a warning from gh never becomes part of an answer, and printed when the call succeeds.
GH_ERRORS=""
LOCK_TAKEN=0
# Each step may fail without stopping the other, since under set -e a failure here would end the
# trap early, leave the lock and replace the run's own exit status.
cleanup() {
    [ -z "${GH_ERRORS}" ] || rm -f "${GH_ERRORS}" || true
    [ -z "${LIVE_FEED:-}" ] || rm -f "${LIVE_FEED}" || true
    [ "${LOCK_TAKEN}" != 1 ] || rmdir "${RELEASE_LOCK}" 2>/dev/null || true
}
trap cleanup EXIT
# gh with the token read once below, set on its own command line and exported to nothing else:
# build.sh, pip, notarytool and wrangler never see it.
RELEASE_GH_TOKEN=""
gh_with_token() {
    local status=0
    quiet
    GH_TOKEN="${RELEASE_GH_TOKEN}" gh "$@" || status=$?
    loud
    return "${status}"
}
# The stored token, in RELEASE_GH_TOKEN, and when it expires, in TOKEN_EXPIRES as seconds since
# the epoch or "none" for one that does not, both from one answer of gh's, so the keychain is read
# once and the two always belong to the same account. Read before the build, with no GH_TOKEN: gh
# names the expiry of the token it stores, and none for a token from the environment. The answer
# holds the token, so it is captured and never printed; 1 when gh has no active account with a
# token, 3 when its answer is in a shape not expected, the reason, which never quotes the answer,
# in AUTH_PROBLEM.
TOKEN_EXPIRES=unknown
AUTH_PROBLEM=""
stored_token() {
    local stored
    local status=0
    quiet
    stored="$(gh auth status --active --no-refresh --hostname "${GITHUB_HOST}" --json hosts --show-token \
        2>/dev/null | "${PYTHON}" -c "${STORED_TOKEN_SCRIPT}" "${GITHUB_HOST}" 2>&1)" || status=$?
    if [ "${status}" = 0 ]; then
        TOKEN_EXPIRES="${stored%%$'\n'*}"
        RELEASE_GH_TOKEN="${stored#*$'\n'}"
    else
        AUTH_PROBLEM="${stored}"
    fi
    loud
    return "${status}"
}
# Whether the token outlives what is left of the run's step: its seconds left, in TOKEN_LEFT, at
# least the margin given. Checked again after the tag's and the release's Return, since a prompt
# can wait for any length of time. A token with no expiry, or one from the environment, whose
# expiry gh cannot say, always passes.
token_lasts() {
    local margin="$1"
    TOKEN_LEFT=none
    case "${TOKEN_EXPIRES}" in none | unknown) return 0 ;; esac
    TOKEN_LEFT=$((TOKEN_EXPIRES - $(date -u +%s)))
    [ "${TOKEN_LEFT}" -ge "${margin}" ]
}
ask_github() {
    local status=0
    if [ -z "${GH_ERRORS}" ] && ! GH_ERRORS="$(mktemp "${TMPDIR:-/tmp}/downtimer-release-gh.XXXXXX" 2>&1)"; then
        GH_ANSWER="gh was not asked, since no temporary file for its errors could be made (${GH_ERRORS})"
        GH_ERRORS=""
        return 2
    fi
    GH_ANSWER="$(gh_with_token api --hostname "${GITHUB_HOST}" "$@" 2>"${GH_ERRORS}")" || status=$?
    if [ "${status}" = 0 ]; then
        cat "${GH_ERRORS}" >&2
        return 0
    fi
    GH_ANSWER="$(cat "${GH_ERRORS}")"
    [[ "${GH_ANSWER}" == *"(HTTP 404)"* ]] && return 1
    return 2
}
# The GitHub release's command, in GITHUB_COMMAND and, printable, in RECOVERY: the run prints and
# runs this one array, and prints it once the tag is read back and judged, so the operator can
# make the release from the files in build/release. --target names the commit built, beside
# --verify-tag and the annotated-tag checks. Its archives are the run's
# own: the package, the disk image unless --no-dmg, then the zip. --repo names the host, since the operator's
# shell has no GH_HOST from this script. gh reads a # in an asset's path as the start of its label,
# so the archives are named by their file names alone and gh runs in build/release.
release_command() {
    local asset
    RELEASE_ASSETS=("${RELEASE_DIR}/${RELEASE_NAME}.pkg")
    [ "${DMG}" = 1 ] && RELEASE_ASSETS+=("${RELEASE_DIR}/${RELEASE_NAME}.dmg")
    RELEASE_ASSETS+=("${RELEASE_DIR}/${RELEASE_NAME}.zip")
    RELEASE_ASSET_NAMES=()
    for asset in "${RELEASE_ASSETS[@]}"; do
        RELEASE_ASSET_NAMES+=("${asset##*/}")
    done
    GITHUB_COMMAND=(gh release create "${TAG}" "${RELEASE_ASSET_NAMES[@]}" --repo "${GITHUB_HOST}/${GITHUB_REPO}"
        --verify-tag --target "${COMMIT}" --title "Downtimer ${VERSION} (${BUILD})" --notes-file "${NOTES}")
    # Every version below 1.0 is a nightly, and a SemVer prerelease such as 1.0.0-rc.1 is one by its
    # name, so either release is a prerelease.
    MAJOR="${VERSION%%.*}"
    [[ "${MAJOR}" =~ ^[0-9]+$ ]] && [ $((10#${MAJOR})) -ge 1 ] && [[ "${VERSION}" != *-* ]] \
        || GITHUB_COMMAND+=(--prerelease)
    printf -v RECOVERY '(cd %q && ' "${RELEASE_DIR}"
    printf -v RECOVERY_COMMAND '%q ' "${GITHUB_COMMAND[@]}"
    RECOVERY="${RECOVERY}${RECOVERY_COMMAND% })"
}
release_command
# The scopes of a classic token, from GitHub's X-OAuth-Scopes header: making a tag and a release
# needs repo, or public_repo for this public repository. .permissions.push is the account's role,
# not the token's. A fine-grained token or an app's sends no such header, and needs Contents:
# write, which shows only when the tag is made. 0 when the scopes do, 1 when they do not, 2 when
# GitHub could not be asked.
token_scopes() {
    ask_github -i "repos/${GITHUB_REPO}" || return 2
    # The header lines only: everything before the first empty line. Read to the end, never
    # stopped early, since a reader that stops early fails the writer under pipefail.
    SCOPES="$(printf '%s\n' "${GH_ANSWER}" | awk '
        /^\r?$/ { body = 1 }
        !body && tolower($0) ~ /^x-oauth-scopes:/ {
            value = $0
            sub(/^[^:]*:[ \t]*/, "", value)
            sub(/\r$/, "", value)
            print "scopes:" value
        }
    ')"
    [ -n "${SCOPES}" ] || return 0
    [[ ",${SCOPES#scopes:}," =~ ,[[:space:]]*(repo|public_repo)[[:space:]]*, ]]
}
# The commit GitHub's tag of the release's name names, in TAGGED: 0 when read, 1 when there is no
# such tag, 2 when GitHub could not be asked. An annotated tag's ref names the tag object, whose
# object is the commit; a lightweight tag's ref names the commit itself.
# TAG_TYPE is "tag" for an annotated tag, whose object names the commit, and "commit" for a
# lightweight one; only an annotated tag naming COMMIT is this release's.
read_tag() {
    local answer
    ask_github "repos/${GITHUB_REPO}/git/ref/tags/${TAG}" --jq '.object.type + " " + .object.sha' \
        || return $?
    answer="${GH_ANSWER}"
    TAG_TYPE="${answer%% *}"
    TAGGED="${answer#* }"
    if [ "${TAG_TYPE}" = tag ]; then
        ask_github "repos/${GITHUB_REPO}/git/tags/${TAGGED}" --jq .object.sha || return 2
        TAGGED="${GH_ANSWER}"
    fi
    return 0
}
# Whether GitHub's main contains COMMIT: 0 when it does, 1 when it does not or GitHub has no such
# commit (the reason in GH_ANSWER), 2 when GitHub could not be asked.
on_main() {
    local compared=0
    ask_github "repos/${GITHUB_REPO}/compare/main...${COMMIT}" --jq .status || compared=$?
    [ "${compared}" = 2 ] && return 2
    if [ "${compared}" = 1 ]; then
        GH_ANSWER="GitHub has no commit ${COMMIT:0:8}; push it to main"
        return 1
    fi
    [ "${GH_ANSWER}" = behind ] || [ "${GH_ANSWER}" = identical ] && return 0
    GH_ANSWER="GitHub compares ${COMMIT:0:8} with main as '${GH_ANSWER}': main does not contain it; merge it to main"
    return 1
}
RELEASE_NOTES=""
SCOPES=""
# Two hours: a release's builds, notarizations and prompts, with room to spare.
TOKEN_MARGIN_SECONDS=7200
# After the tag's and the release's Return, what is left of the step takes seconds.
TOKEN_STEP_MARGIN_SECONDS=300
# From gh's JSON for the host given, the active account's token expiry, in seconds since the epoch
# or "none", on the first line, and its token on the second. Any other shape fails, rather than
# pass a token it could not read, with a reason that never quotes the answer, which holds a token.
STORED_TOKEN_SCRIPT='
import datetime, json, sys
try:
    accounts = json.loads(sys.stdin.read())["hosts"].get(sys.argv[1], [])
    active = [account for account in accounts if account.get("active")]
    if not active or not active[0].get("token"):
        print("no active account with a token")
        sys.exit(1)
    expires = active[0].get("tokenExpiresAt") or ""
    if not expires:
        print("none")
    else:
        moment = datetime.datetime.fromisoformat(expires.replace("Z", "+00:00"))
        print(int(moment.timestamp()))
    print(active[0]["token"])
except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
    print("gh answered in a shape not expected ({})".format(type(error).__name__))
    sys.exit(3)
'

# What exit 9 says when this commit's tag is on GitHub already: the tag says nothing about its uploads,
# and build/release may hold another run's archives since, so it names the recovery file when there is
# one, and otherwise what to check is live before the release is made by hand.
if [ -e "${RELEASE_DIR}/recovery.txt" ]; then
    TAG_MADE_NEXT="${RELEASE_DIR}/recovery.txt has the commands that finish it, as docs/releasing.md, \"If the run stops after its first upload\", says"
else
    TAG_MADE_NEXT="No recovery file names that run, so check what it published before making the release by hand, as docs/releasing.md says for this exit:"
    published=("${ZIP_OBJECT}")
    [ "${DMG}" != 1 ] || published+=("${DMG_OBJECT}" "${DMG_ALIAS_NAME}")
    published+=("${PKG_OBJECT}" "${PKG_ALIAS_NAME}")
    for object in "${published[@]}" "${POINTER_OBJECT}" "${FEED_NAME}"; do
        TAG_MADE_NEXT+=" curl -q -sI https://${RELEASE_DOMAIN}/${object};"
    done
    TAG_MADE_NEXT+=" and the feed must list build ${BUILD}"
fi
# The versions of the feed's items of the build given, one per line, read as release_feed.py
# reads a feed; it fails on a file that is not an appcast.
FEED_BUILD_SCRIPT='
import sys
sys.path.insert(0, sys.argv[1])
import release_feed
items = release_feed.read_feed_items(sys.argv[2])
print("\n".join(item.get("shortVersionString", "?") for item in items if item.get("version") == sys.argv[3]))
'
GH_ANSWER=""
if [ "${LOCAL}" != 1 ]; then
    # gh and a token it can use come first, since every check after asks GitHub through them; the
    # checks after each run whenever there is a token, so a dry run reports every one that fails.
    GITHUB_READY=1
    if ! command -v gh >/dev/null; then
        refuse "${EXIT_NO_GH}" "no gh on PATH, which makes the tag and the release"
        GITHUB_READY=0
    # The token the environment gave gh, or the one it stores, read once, with no refresh, and set
    # on every gh call after, so none of them reads the keychain or refreshes it; never printed,
    # and exported to nothing else.
    elif [ "${INHERITED}" = 1 ]; then
        quiet
        RELEASE_GH_TOKEN="${INHERITED_GH_TOKEN}"
        loud
    else
        stored_token && stored=0 || stored=$?
        if [ "${stored}" = 3 ]; then
            refuse "${EXIT_NO_GH}" "${AUTH_PROBLEM}, from gh auth status --json hosts --show-token; this script needs a gh that answers it, 2.108.0 known good, and this one is $(gh --version 2>&1 | head -n 1)"
            GITHUB_READY=0
        elif [ "${stored}" != 0 ]; then
            refuse "${EXIT_NO_GH}" "gh has no token for ${GITHUB_HOST} it can hand over without a refresh (${AUTH_PROBLEM}); run gh auth status, or gh auth login"
            GITHUB_READY=0
        fi
    fi
    if [ "${GITHUB_READY}" = 1 ] \
        && ! GH_STATUS="$(gh_with_token auth status --active --no-refresh --hostname "${GITHUB_HOST}" 2>&1)"; then
        echo "${GH_STATUS}" >&2
        refuse "${EXIT_NO_GH}" "gh's active account is not logged in to ${GITHUB_HOST}, or its token expired (never refreshed here, since a refresh rotates it); run gh auth status, or gh auth login"
        GITHUB_READY=0
    fi
    if [ "${GITHUB_READY}" = 1 ]; then
        # An expiring token must outlive the run: a release waits at its prompts, and its token is
        # never refreshed.
        token_lasts "${TOKEN_MARGIN_SECONDS}" \
            || refuse "${EXIT_NO_GH}" "gh's token for ${GITHUB_HOST} expires in ${TOKEN_LEFT} seconds, under the ${TOKEN_MARGIN_SECONDS} a release may take; run gh auth refresh, then run again"
        token_scopes && scoped=0 || scoped=$?
        if [ "${scoped}" = 2 ]; then
            refuse "${EXIT_NO_GH}" "gh could not ask GitHub what its token for ${GITHUB_HOST} may do: ${GH_ANSWER:0:300}"
        elif [ "${scoped}" = 1 ]; then
            refuse "${EXIT_NO_GH}" "gh's token for ${GITHUB_HOST} has neither the repo nor the public_repo scope (${SCOPES#scopes:}), so it can create no tag or release; run gh auth refresh --scopes repo, or log in with a token that has it"
        fi
        ask_github "repos/${GITHUB_REPO}" --jq .permissions.push && [ "${GH_ANSWER}" = true ] \
            || refuse "${EXIT_NO_GH}" "gh's account cannot push to ${GITHUB_REPO}, so it can create no tag or release: ${GH_ANSWER}"
    fi
    [ "${GITHUB_READY}" != 1 ] || [ -z "${INHERITED_GH_TOKEN_NAME}" ] \
        || echo "$(stamp) gh uses the token in ${INHERITED_GH_TOKEN_NAME} from the environment, and nothing else is given it; gh cannot say when that token expires, so its expiry is not checked"
    if [ -z "${COMMIT}" ]; then
        refuse "${EXIT_NOT_ON_MAIN}" "could not read the commit HEAD names"
    elif [ "${GITHUB_READY}" = 1 ]; then
        on_main && contained=0 || contained=$?
        if [ "${contained}" = 1 ]; then
            refuse "${EXIT_NOT_ON_MAIN}" "${GH_ANSWER}"
        elif [ "${contained}" = 2 ]; then
            refuse "${EXIT_NO_GH}" "gh could not compare ${COMMIT:0:8} with main: ${GH_ANSWER}"
        fi
    fi
    if [ "${GITHUB_READY}" = 1 ]; then
        read_tag && found=0 || found=$?
        if [ "${found}" = 0 ] && [ "${TAG_TYPE}" = tag ] && [ "${TAGGED}" = "${COMMIT}" ]; then
            refuse "${EXIT_TAG_EXISTS}" "the tag ${TAG} is on GitHub already and names this commit, so a run made it and stopped. ${TAG_MADE_NEXT}"
        elif [ "${found}" = 0 ]; then
            refuse "${EXIT_TAG_EXISTS}" "the tag ${TAG} is on GitHub already, a ${TAG_TYPE} naming ${TAGGED}, not an annotated tag naming ${COMMIT:0:8}; pick another BUILD_VERSION"
        elif [ "${found}" = 2 ]; then
            refuse "${EXIT_NO_GH}" "gh could not ask GitHub for the tag ${TAG}: ${GH_ANSWER}"
        fi
    fi
    # The build's zip on the update host. An archive is cached for a year as immutable, so a run
    # that uploaded it again under the same name would leave copies that differ from the feed's
    # signature; only R2's 404 passes. The query string skips any copy Cloudflare cached.
    if ! ARCHIVE_STATUS="$(curl -q --silent --show-error --proto '=https' --max-time 60 --head \
        --output /dev/null --write-out '%{http_code}' \
        "https://${RELEASE_DOMAIN}/${ZIP_OBJECT}?release=$(date -u +%Y%m%d%H%M%S)" 2>&1)"; then
        refuse "${EXIT_PUBLISHED}" "could not check whether https://${RELEASE_DOMAIN}/${ZIP_OBJECT} is uploaded already (${ARCHIVE_STATUS}); its archives are never written twice, so run again once the host answers"
    elif [ "${ARCHIVE_STATUS}" != 404 ]; then
        refuse "${EXIT_PUBLISHED}" "https://${RELEASE_DOMAIN}/${ZIP_OBJECT} answered ${ARCHIVE_STATUS}, not 404, so this build may be uploaded already, and its archives are never written twice; docs/releasing.md, \"If the run stops after its first upload\", says how to finish it or release another BUILD_VERSION"
    fi
    # The live feed must have no item of this build number: release_feed.py keeps one item per
    # build, so this build would replace that item, and a Mac on it would never see this one as
    # newer. Only 200 is read and only 404 is no feed; the copy goes to a temporary file, since
    # build/release is not this run's until the lock.
    if ! LIVE_FEED="$(mktemp "${TMPDIR:-/tmp}/downtimer-release-feed.XXXXXX" 2>&1)"; then
        refuse "${EXIT_PUBLISHED}" "could not make a temporary file to check ${FEED_URL} for an item of build ${BUILD} (${LIVE_FEED}); its TMPDIR must be writable"
        LIVE_FEED=""
    elif ! LIVE_STATUS="$(curl -q --silent --show-error --proto '=https' --max-time 60 --output "${LIVE_FEED}" \
        --write-out '%{http_code}' "${FEED_URL}?release=$(date -u +%Y%m%d%H%M%S)" 2>&1)"; then
        refuse "${EXIT_PUBLISHED}" "could not fetch ${FEED_URL} to check for an item of build ${BUILD} (${LIVE_STATUS}); run again once the host answers"
    elif [ "${LIVE_STATUS}" = 200 ]; then
        if ! SAME_BUILD="$("${PYTHON}" -c "${FEED_BUILD_SCRIPT}" "${REPO_ROOT}/tools" "${LIVE_FEED}" "${BUILD}" 2>&1)"; then
            refuse "${EXIT_PUBLISHED}" "could not read ${FEED_URL} to check for an item of build ${BUILD}: ${SAME_BUILD}"
        elif [ -n "${SAME_BUILD}" ]; then
            refuse "${EXIT_PUBLISHED}" "${FEED_URL} has an item of build ${BUILD} already, version ${SAME_BUILD}; the feed keeps one item per build, so this one would replace it, and a Mac on that build would never see this one as newer. Set BUILD_VERSION to a later build"
        fi
    elif [ "${LIVE_STATUS}" != 404 ]; then
        refuse "${EXIT_PUBLISHED}" "${FEED_URL} answered ${LIVE_STATUS} when asked for its items of build ${BUILD}; only 200 or 404 can be checked, so run again once it answers"
    fi
    [ -z "${LIVE_FEED}" ] || rm -f "${LIVE_FEED}" || true
    LIVE_FEED=""
    # The notes, from CHANGELOG.md as the commit has it, not the working file: the section headed
    # [<version>+<build>] if there is one, else the first headed [<version>], with a bullet line
    # naming "<version> (<build>)", without its heading and link definitions. A section headed
    # for the build decides alone, so a build of it that no bullet names is refused rather than
    # given an older section. A mention outside a bullet, inside a fenced code block, or inside a
    # longer version or build such as 10.1.0 for 0.1.0, does not count, and Unreleased never
    # matches. awk reads to the end and stops nothing early: under pipefail, a reader that exits
    # first fails git show on a long changelog with SIGPIPE.
    release_notes() {
        git -C "${REPO_ROOT}" show "${COMMIT}:CHANGELOG.md" 2>/dev/null \
            | awk -v version="${VERSION}" -v build="${BUILD}" '
            BEGIN {
                escaped_version = version
                gsub(/[.]/, "[.]", escaped_version)
                escaped_build = build
                gsub(/[.]/, "[.]", escaped_build)
                pattern = "(^|[^0-9A-Za-z.+-])" escaped_version " [(]" escaped_build "[)]([^0-9A-Za-z]|$)"
            }
            # The length of the run of backticks or tildes, three or more, that starts a line after
            # up to three spaces, or 0; the character in fence_char, what follows in fence_rest.
            function fence_run(line,    stripped, count) {
                stripped = line
                sub(/^ ? ? ?/, "", stripped)
                fence_char = substr(stripped, 1, 1)
                if (fence_char != "`" && fence_char != "~") return 0
                count = 0
                while (substr(stripped, count + 1, 1) == fence_char) count++
                fence_rest = substr(stripped, count + 1)
                return count >= 3 ? count : 0
            }
            # Whether `rest` has a run of exactly `size` backticks.
            function closing_run(rest, size,    position, count) {
                position = 1
                while (position <= length(rest)) {
                    if (substr(rest, position, 1) != "`") { position++; continue }
                    count = 0
                    while (substr(rest, position + count, 1) == "`") count++
                    if (count == size) return 1
                    position += count
                }
                return 0
            }
            # The line without its HTML comments, read a character at a time: a run of backticks
            # opens inline code, which a run of the same length closes, and <!-- inside it is text.
            # in_comment carries a comment on to the next line.
            function without_comments(line,    kept, position, size, run, code_run) {
                kept = ""
                position = 1
                size = length(line)
                code_run = 0
                while (position <= size) {
                    if (in_comment) {
                        if (substr(line, position, 3) == "-->") { in_comment = 0; position += 3 }
                        else position++
                        continue
                    }
                    if (substr(line, position, 1) == "`") {
                        run = 0
                        while (substr(line, position + run, 1) == "`") run++
                        # A run opens inline code only when a run of the same length closes it
                        # later on the line; otherwise its backticks are text.
                        if (!code_run && closing_run(substr(line, position + run), run)) code_run = run
                        else if (run == code_run) code_run = 0
                        kept = kept substr(line, position, run)
                        position += run
                        continue
                    }
                    if (!code_run && substr(line, position, 4) == "<!--") {
                        in_comment = 1
                        position += 4
                        continue
                    }
                    kept = kept substr(line, position, 1)
                    position++
                }
                return kept
            }
            function finish() {
                if (kind && named) {
                    if (kind == 2) { found = 1; result = body }
                    else if (fallback == "") fallback = body
                }
            }
            found { next }
            # An HTML comment, <!-- to -->, on one line or across several, outside a code block and
            # outside inline code, is neither a heading nor a naming bullet, and is kept out of the
            # notes; a line that was nothing but comment is dropped.
            !fenced && !in_pre {
                kept = without_comments($0)
                if (kept != $0) {
                    if (kept ~ /^[ \t]*$/) next
                    $0 = kept
                }
            }
            # A fence opens or closes a code block, whose lines are never headings, link
            # definitions or naming bullets, and are kept in the notes as they are. Only the
            # character that opened it, at least as many times, with nothing after, closes it.
            # Inside a <pre> block a fence is text: only </pre> closes the block.
            {
                run = in_pre ? 0 : fence_run($0)
                fence_line = 0
                if (!fenced && run) {
                    fence_line = 1
                    open_char = fence_char
                    open_length = run
                } else if (fenced && run && fence_char == open_char && run >= open_length &&
                    fence_rest ~ /^[ \t]*$/) {
                    fence_line = 1
                }
            }
            # An HTML <pre> block, from the line that opens it to the line that closes it, is kept
            # in the notes as it is, like a code block, and has no headings or naming bullets. Only
            # <pre at the start of a line, indented up to three spaces, opens one, as CommonMark
            # has it, so a mention of `<pre>` within the text of a bullet opens nothing.
            !fenced && !fence_line {
                lowered = tolower($0)
                if (!in_pre && lowered ~ /^ ? ? ?<pre([ \t>]|$)/) in_pre = 1
                pre_close = in_pre && lowered ~ /<\/pre>/
            }
            # A heading names the version with "] " after it, or "]" ending the line.
            !fenced && !in_pre && /^## / {
                finish()
                if (found) next
                kind = 0
                if (index($0, "## [" version "] ") == 1 || $0 == "## [" version "]") kind = 1
                if (index($0, "## [" version "+" build "] ") == 1 || $0 == "## [" version "+" build "]") {
                    kind = 2
                    own = 1
                }
                body = ""
                named = 0
                next
            }
            !fenced && !in_pre && /^\[[^]]+\]: / { next }
            kind && (body != "" || $0 != "") {
                body = body $0 "\n"
                if (!fenced && !fence_line && !in_pre && /^- / && $0 ~ pattern) named = 1
            }
            fence_line { fenced = !fenced }
            pre_close { in_pre = 0; pre_close = 0 }
            END {
                if (!found) finish()
                if (!found && !own && fallback != "") { found = 1; result = fallback }
                if (found) printf "%s", result
                exit !found
            }
        '
    }
    [ -z "${COMMIT}" ] || RELEASE_NOTES="$(release_notes)" || RELEASE_NOTES=""
    if [ -z "${RELEASE_NOTES}" ]; then
        refuse "${EXIT_NO_NOTES}" "no section of CHANGELOG.md, as ${COMMIT:0:8} has it, has a bullet naming ${VERSION} (${BUILD}), or its [${VERSION}+${BUILD}] section has none; move Unreleased to it as docs/releasing.md says, commit and push, or set BUILD_VERSION to the build it names"
    fi
fi

# One release at a time, from the first write to the last upload. A second run, a dry run
# included, empties build/release and rebuilds build/Downtimer.app, so while the first waits at
# an upload prompt it would upload the second's files under its own names. mkdir is atomic, and
# the lock is removed on every exit; one left by a run that was killed is removed by hand.
RELEASE_LOCK="${REPO_ROOT}/build/release.lock"
mkdir -p "${REPO_ROOT}/build" \
    || fatal "${EXIT_RELEASE_SETUP}" "could not create ${REPO_ROOT}/build to take ${RELEASE_LOCK}"
mkdir "${RELEASE_LOCK}" 2>/dev/null \
    || fatal "${EXIT_RELEASE_SETUP}" "another release holds ${RELEASE_LOCK}; if none is running, rmdir it"
LOCK_TAKEN=1
# A release that stopped after its first upload left its recovery file, with the archives the feed
# was signed for, in build/release; any run would empty that folder, so none starts until the
# release is finished and the file removed.
[ ! -e "${RELEASE_DIR}/recovery.txt" ] \
    || fatal "${EXIT_RELEASE_SETUP}" "${RELEASE_DIR}/recovery.txt is there: a release stopped after its first upload, and build/release holds the files that finish it. Finish it as docs/releasing.md, \"If the run stops after its first upload\", says, then rm ${RELEASE_DIR}/recovery.txt"

echo "$(stamp) release to ${RELEASE_BUCKET} at ${FEED_URL}$([ "${DRY_RUN}" = 1 ] && echo ', dry run')"
{ rm -rf "${RELEASE_DIR}" && mkdir -p "${RELEASE_DIR}"; } \
    || fatal "${EXIT_RELEASE_SETUP}" "could not empty and recreate ${RELEASE_DIR}"
printf '%s\n' "${RELEASE_NOTES}" >"${NOTES}" \
    || fatal "${EXIT_RELEASE_SETUP}" "could not write ${NOTES}"
# A dry run without a key signs with a throwaway one, kept in build/release and never uploaded.
if [ -z "${UPDATE_KEY_FILE}" ]; then
    UPDATE_KEY_FILE="${RELEASE_DIR}/dry-run-ed25519"
    (umask 077 && head -c 32 /dev/urandom | base64 >"${UPDATE_KEY_FILE}") \
        || fatal "${EXIT_KEY}" "could not write a throwaway key to ${UPDATE_KEY_FILE}"
    echo "$(stamp) dry run: signing with a throwaway key, ${UPDATE_KEY_FILE}"
fi
if ! DERIVED_PUBLIC_KEY="$("${PYTHON}" "${REPO_ROOT}/tools/release_feed.py" --key "${UPDATE_KEY_FILE}" --public-key)"; then
    fatal "${EXIT_KEY}" "could not read the update key ${UPDATE_KEY_FILE}"
fi
if [ -n "${UPDATE_PUBLIC_KEY}" ] && [ "${UPDATE_PUBLIC_KEY}" != "${DERIVED_PUBLIC_KEY}" ]; then
    fatal "${EXIT_KEY}" "UPDATE_PUBLIC_KEY is not ${UPDATE_KEY_FILE}'s public half (${DERIVED_PUBLIC_KEY})"
fi
UPDATE_PUBLIC_KEY="${DERIVED_PUBLIC_KEY}"

# 1. The build, never installed: the release is the bundle in build/, not a copy that replaces
# the operator's own. Ad hoc in a dry run, so a SIGNING_IDENTITY in the environment is cleared.
BUILD_IDENTITY="${SIGNING_IDENTITY}"
[ "${DRY_RUN}" = 1 ] && BUILD_IDENTITY=""
echo "$(stamp) building$([ -n "${BUILD_IDENTITY}" ] && echo " as ${BUILD_IDENTITY}" || echo ' ad hoc')"
BUILD_STATUS=0
SIGNING_IDENTITY="${BUILD_IDENTITY}" UPDATE_PUBLIC_KEY="${UPDATE_PUBLIC_KEY}" BUILD_VERSION="${BUILD}" \
    UPDATE_FEED_URL="${FEED_URL}" INSTALL_DIR="" "${REPO_ROOT}/build.sh" || BUILD_STATUS=$?
[ "${BUILD_STATUS}" = 0 ] || fatal "${EXIT_BUILD}" "build.sh exited ${BUILD_STATUS}; docs/build-and-delivery.md's table says why"
# The release's own copy, in build/release: another build.sh in this checkout replaces
# build/Downtimer.app, and one that ran while this run notarized would have this run archive its
# bundle. Every check, notarization, staple and archive below is of the copy.
ditto "${APP}" "${RELEASE_DIR}/Downtimer.app" \
    || fatal "${EXIT_BUILT_APP}" "could not copy ${APP} into ${RELEASE_DIR}"
APP="${RELEASE_DIR}/Downtimer.app"
# What the bundle says it is, read back rather than assumed, and held to the release's name and
# the commit the tag will name. The marketing version is "<version> (<commit>)", the commit being
# build.sh's short id, marked -mod for a dirty tree, which still names the commit.
info_value() { plutil -extract "$1" raw -o - "${APP}/Contents/Info.plist" 2>/dev/null || true; }
SHORT_VERSION="$(info_value CFBundleShortVersionString)"
BUNDLE_BUILD="$(info_value CFBundleVersion)"
# Exactly "<version> (<commit id>)"; "-mod" after the id is a tree that changed, which a dry run
# and --local may build and a release refuses, since its tag would name a commit that does not
# contain the build.
case "${SHORT_VERSION}" in
    "${VERSION} (${COMMIT_ID})") [ -n "${COMMIT_ID}" ] \
        || fatal "${EXIT_BUILT_APP}" "no commit to hold ${APP} to" ;;
    "${VERSION} (${COMMIT_ID}-mod)")
        [ -n "${COMMIT_ID}" ] && [ "${PUBLISH}" != 1 ] \
            || fatal "${EXIT_BUILT_APP}" "${APP} is '${SHORT_VERSION}', built from uncommitted changes; the tree changed after it was checked" ;;
    *) fatal "${EXIT_BUILT_APP}" "${APP} is '${SHORT_VERSION}', not '${VERSION} (${COMMIT_ID})'" ;;
esac
[ "${BUNDLE_BUILD}" = "${BUILD}" ] \
    || fatal "${EXIT_BUILT_APP}" "${APP} is build '${BUNDLE_BUILD}', not ${BUILD}"
# HEAD and the tree as they were checked, so what is uploaded and tagged is still that commit.
[ "$(git -C "${REPO_ROOT}" rev-parse --verify --quiet 'HEAD^{commit}' || true)" = "${COMMIT}" ] \
    || fatal "${EXIT_BUILT_APP}" "HEAD moved from ${COMMIT:0:8} while ${APP} was built"
if [ "${PUBLISH}" = 1 ]; then
    AFTER_BUILD="$(git -C "${REPO_ROOT}" --work-tree="${REPO_ROOT}" status --porcelain --untracked-files=all 2>&1)" \
        && [ -z "${AFTER_BUILD}" ] \
        || fatal "${EXIT_BUILT_APP}" "the tree changed while ${APP} was built: ${AFTER_BUILD}"
    hidden_paths \
        || fatal "${EXIT_BUILT_APP}" "paths were marked assume-unchanged or skip-worktree while ${APP} was built: ${HIDDEN}"
    bundled_outside "${COMMIT}" \
        || fatal "${EXIT_BUILT_APP}" "the build read files ${COMMIT:0:8} does not have, or symlinks, or they could not be listed: ${HIDDEN}"
fi
[ "$(info_value DowntimerUpdateFeedURL)" = "${FEED_URL}" ] \
    || fatal "${EXIT_BUILT_APP}" "${APP} does not seal ${FEED_URL} as DowntimerUpdateFeedURL"
[ "$(info_value DowntimerUpdatePublicEDKey)" = "${UPDATE_PUBLIC_KEY}" ] \
    || fatal "${EXIT_BUILT_APP}" "${APP} does not seal the update key's public half"
echo "$(stamp) built ${SHORT_VERSION}, build ${BUILD}"

# 2. The archive notarytool submits. It is replaced after stapling, because a ticket stapled to
# the app is only in an archive made afterwards.
SUBMISSION_ZIP="${RELEASE_DIR}/notarize-${RELEASE_NAME}.zip"
ditto -c -k --keepParent "${APP}" "${SUBMISSION_ZIP}" \
    || fatal "${EXIT_ZIP}" "ditto could not zip ${APP}"

# 3. to 5. Submitted with --wait, the status read from notarytool's JSON with plutil, the
# service's log printed when it is not Accepted; then stapled, validated, and assessed.
notarize() {
    local file="$1" submit_exit="$2" status_exit="$3" result status identifier
    result="${RELEASE_DIR}/notary-$(basename "${file}").json"
    echo "$(stamp) submitting $(basename "${file}") as profile ${NOTARY_PROFILE}"
    xcrun notarytool submit "${file}" --keychain-profile "${NOTARY_PROFILE}" --wait \
        --output-format json >"${result}" \
        || { cat "${result}" >&2; fatal "${submit_exit}" "the submission of ${file} failed"; }
    status="$(plutil -extract status raw -o - "${result}" 2>/dev/null || true)"
    identifier="$(plutil -extract id raw -o - "${result}" 2>/dev/null || true)"
    echo "$(stamp) submission ${identifier:-unknown}: ${status:-no status}"
    if [ "${status}" != "Accepted" ]; then
        [ -n "${identifier}" ] \
            && { xcrun notarytool log "${identifier}" --keychain-profile "${NOTARY_PROFILE}" >&2 || true; }
        fatal "${status_exit}" "${file} was not accepted (${status:-no status})"
    fi
}
if [ "${DRY_RUN}" = 1 ]; then
    echo "$(stamp) dry run: not notarizing, stapling or assessing ${APP}"
else
    notarize "${SUBMISSION_ZIP}" "${EXIT_APP_SUBMIT}" "${EXIT_APP_NOT_ACCEPTED}"
    xcrun stapler staple "${APP}" || fatal "${EXIT_APP_STAPLE}" "stapling ${APP} failed"
    xcrun stapler validate "${APP}" || fatal "${EXIT_APP_VALIDATE}" "the ticket stapled to ${APP} does not validate"
    # --type execute: what a Mac decides when the app is opened, which the updater's own
    # requirement (a notarized Developer ID application) stands in for after an update.
    spctl --assess --type execute --verbose=2 "${APP}" \
        || fatal "${EXIT_APP_GATEKEEPER}" "Gatekeeper refuses ${APP}"
fi
rm -f "${SUBMISSION_ZIP}"

# 6. The release archive, from the stapled app. The updater unpacks it with ditto -x -k.
RELEASE_ZIP="${RELEASE_DIR}/${RELEASE_NAME}.zip"
ditto -c -k --keepParent "${APP}" "${RELEASE_ZIP}" \
    || fatal "${EXIT_RELEASE_ZIP}" "ditto could not zip the stapled ${APP}"
echo "$(stamp) ${RELEASE_ZIP}"

# The disk image for automated downloads, the smaller one: the stapled app alone, with no link to
# /Applications, since a person installs from the package and a drag onto that link would make a
# copy owned by root. ULMO is LZMA, readable from macOS 10.15, under the app's floor of 13, and
# about 30% smaller than ULFO. Made uncompressed first and then converted: hdiutil create writing
# ULMO in one step packs the app's many small files badly, 10.84 MB for an app that converts to
# 9.14. Signed, then notarized and stapled on its own, since its ticket is not the app's. The feed
# never names it.
RELEASE_DMG=""
if [ "${DMG}" = 1 ]; then
    RELEASE_DMG="${RELEASE_DIR}/${RELEASE_NAME}.dmg"
    DMG_ROOT="${RELEASE_DIR}/dmg-root"
    DMG_UNCOMPRESSED="${RELEASE_DIR}/dmg-uncompressed.dmg"
    { mkdir -p "${DMG_ROOT}" && ditto "${APP}" "${DMG_ROOT}/Downtimer.app"; } \
        || fatal "${EXIT_DMG_CREATE}" "could not stage ${DMG_ROOT}"
    hdiutil create -fs APFS -format UDRO -volname Downtimer -srcfolder "${DMG_ROOT}" "${DMG_UNCOMPRESSED}" \
        || fatal "${EXIT_DMG_CREATE}" "hdiutil could not create ${DMG_UNCOMPRESSED}"
    hdiutil convert "${DMG_UNCOMPRESSED}" -format ULMO -o "${RELEASE_DMG}" \
        || fatal "${EXIT_DMG_CREATE}" "hdiutil could not compress ${DMG_UNCOMPRESSED} into ${RELEASE_DMG}"
    rm -rf "${DMG_ROOT}" "${DMG_UNCOMPRESSED}"
    hdiutil verify "${RELEASE_DMG}" || fatal "${EXIT_DMG_VERIFY}" "${RELEASE_DMG} does not verify"
    if [ "${DRY_RUN}" = 1 ]; then
        codesign --sign - --timestamp=none "${RELEASE_DMG}" \
            || fatal "${EXIT_DMG_SIGN}" "codesign could not sign ${RELEASE_DMG} ad hoc"
        echo "$(stamp) dry run: not notarizing, stapling or assessing ${RELEASE_DMG}"
    else
        codesign --sign "${SIGNING_IDENTITY}" --timestamp "${RELEASE_DMG}" \
            || fatal "${EXIT_DMG_SIGN}" "codesign could not sign ${RELEASE_DMG}"
        notarize "${RELEASE_DMG}" "${EXIT_DMG_SUBMIT}" "${EXIT_DMG_NOT_ACCEPTED}"
        xcrun stapler staple "${RELEASE_DMG}" || fatal "${EXIT_DMG_STAPLE}" "stapling ${RELEASE_DMG} failed"
        xcrun stapler validate "${RELEASE_DMG}" \
            || fatal "${EXIT_DMG_VALIDATE}" "the ticket stapled to ${RELEASE_DMG} does not validate"
        # --type open with the primary-signature context is how a downloaded disk image is
        # assessed when it is opened; --type execute would refuse it as not an app.
        spctl --assess --type open --context context:primary-signature -vv "${RELEASE_DMG}" \
            || fatal "${EXIT_DMG_GATEKEEPER}" "Gatekeeper refuses ${RELEASE_DMG}"
    fi
    echo "$(stamp) ${RELEASE_DMG}"
fi

# The installer package for a person's first download, the splash page's button: the stapled app
# at Applications/Downtimer.app, in a distribution package whose Installer offers two
# destinations, "Install for me only" (the person's own ~/Applications, no administrator password,
# owned by them, so the updater replaces it in place) and "Install for all users of this computer"
# (/Applications, owned by root). productbuild --synthesize writes both domains, the arm64-only
# hostArchitectures and the minimum macOS from the --product requirements, which
# packaging/product-requirements.plist holds for swiftpkg; the Distribution is then given its title,
# loses the third domain (any volume), and is checked. Bundle relocation is off for every bundle,
# as munkipkg's suppress_bundle_relocation does. Signed with the Developer ID Installer identity,
# then notarized and stapled on its own; a dry run leaves it unsigned.
# Every bundle in pkgbuild --analyze's list, the app's nested ones included, with relocation off.
PKG_COMPONENT_SCRIPT='
import plistlib, sys
def fixed(bundles):
    for bundle in bundles:
        bundle["BundleIsRelocatable"] = False
        fixed(bundle.get("ChildBundles", []))
with open(sys.argv[1], "rb") as handle:
    bundles = plistlib.load(handle)
fixed(bundles)
with open(sys.argv[1], "wb") as handle:
    plistlib.dump(bundles, handle)
'
# What productbuild --synthesize --product reads, as packaging/product-requirements.plist has it:
# the home folder offered, Apple silicon alone, and the minimum macOS given.
PKG_REQUIREMENTS_SCRIPT='
import plistlib, sys
with open(sys.argv[1], "wb") as handle:
    plistlib.dump({"arch": ["arm64"], "home": True, "os": [sys.argv[2]]}, handle)
'
# The synthesized Distribution, checked, then given the title and the two destinations: it fails,
# naming what is wrong, unless hostArchitectures is arm64 alone, the minimum macOS is the one given
# and the home folder and the whole computer are both offered. enable_anywhere goes to false, so
# Installer offers no other volume, and customize stays never, so there is no package to untick.
PKG_DISTRIBUTION_SCRIPT='
import sys
import xml.etree.ElementTree as ElementTree
path, title, min_os = sys.argv[1:4]
tree = ElementTree.parse(path)
root = tree.getroot()
options = root.find("options")
domains = root.find("domains")
os_version = root.find("volume-check/allowed-os-versions/os-version")
problems = []
if options is None or options.get("hostArchitectures") != "arm64":
    problems.append("hostArchitectures is not arm64 alone")
if os_version is None or os_version.get("min") != min_os:
    problems.append("the minimum macOS is not " + min_os)
if domains is None or not all(domains.get(name) == "true" for name in ("enable_currentUserHome", "enable_localSystem")):
    problems.append("the home folder and the whole computer are not both offered")
if problems:
    print("; ".join(problems))
    sys.exit(1)
options.set("customize", "never")
domains.set("enable_anywhere", "false")
for old in root.findall("title"):
    root.remove(old)
element = ElementTree.Element("title")
element.text = title
root.insert(0, element)
ElementTree.indent(tree, space="    ")
tree.write(path, encoding="utf-8", xml_declaration=True)
'
RELEASE_PKG="${RELEASE_DIR}/${RELEASE_NAME}.pkg"
PKG_WORK="${RELEASE_DIR}/pkg-work"
PKG_ROOT="${PKG_WORK}/root"
PKG_COMPONENT="${PKG_WORK}/Downtimer-component.pkg"
PKG_DISTRIBUTION="${PKG_WORK}/Distribution"
PKG_UNSIGNED="${RELEASE_PKG}"
[ "${DRY_RUN}" = 1 ] || PKG_UNSIGNED="${PKG_WORK}/unsigned.pkg"
{ mkdir -p "${PKG_ROOT}/Applications" && ditto "${APP}" "${PKG_ROOT}/Applications/Downtimer.app"; } \
    || fatal "${EXIT_PKG_CREATE}" "could not stage ${PKG_ROOT}"
pkgbuild --analyze --root "${PKG_ROOT}" "${PKG_WORK}/component.plist" \
    || fatal "${EXIT_PKG_CREATE}" "pkgbuild could not list the bundles in ${PKG_ROOT}"
"${PYTHON}" -c "${PKG_COMPONENT_SCRIPT}" "${PKG_WORK}/component.plist" \
    || fatal "${EXIT_PKG_CREATE}" "could not turn off bundle relocation in ${PKG_WORK}/component.plist"
pkgbuild --root "${PKG_ROOT}" --component-plist "${PKG_WORK}/component.plist" \
    --identifier "${PKG_IDENTIFIER}" --version "${PKG_VERSION}" --install-location / \
    --ownership recommended "${PKG_COMPONENT}" \
    || fatal "${EXIT_PKG_CREATE}" "pkgbuild could not build ${PKG_COMPONENT}"
"${PYTHON}" -c "${PKG_REQUIREMENTS_SCRIPT}" "${PKG_WORK}/requirements.plist" "${PKG_MIN_OS}" \
    || fatal "${EXIT_PKG_CREATE}" "could not write ${PKG_WORK}/requirements.plist"
productbuild --synthesize --product "${PKG_WORK}/requirements.plist" --package "${PKG_COMPONENT}" \
    "${PKG_DISTRIBUTION}" \
    || fatal "${EXIT_PKG_CREATE}" "productbuild could not write ${PKG_DISTRIBUTION}"
if ! DISTRIBUTION_PROBLEM="$("${PYTHON}" -c "${PKG_DISTRIBUTION_SCRIPT}" "${PKG_DISTRIBUTION}" \
    "${PKG_TITLE}" "${PKG_MIN_OS}" 2>&1)"; then
    fatal "${EXIT_PKG_CREATE}" "${PKG_DISTRIBUTION} is not the one a release ships: ${DISTRIBUTION_PROBLEM}"
fi
productbuild --distribution "${PKG_DISTRIBUTION}" --package-path "${PKG_WORK}" --version "${PKG_VERSION}" \
    "${PKG_UNSIGNED}" \
    || fatal "${EXIT_PKG_CREATE}" "productbuild could not build ${PKG_UNSIGNED}"
if [ "${DRY_RUN}" = 1 ]; then
    echo "$(stamp) dry run: not signing, notarizing, stapling or assessing ${RELEASE_PKG}"
else
    productsign --sign "${INSTALLER_IDENTITY}" --timestamp "${PKG_UNSIGNED}" "${RELEASE_PKG}" \
        || fatal "${EXIT_PKG_SIGN}" "productsign could not sign ${RELEASE_PKG} as ${INSTALLER_IDENTITY}, packaging/build-info.plist's Installer identity"
    notarize "${RELEASE_PKG}" "${EXIT_PKG_SUBMIT}" "${EXIT_PKG_NOT_ACCEPTED}"
    xcrun stapler staple "${RELEASE_PKG}" || fatal "${EXIT_PKG_STAPLE}" "stapling ${RELEASE_PKG} failed"
    xcrun stapler validate "${RELEASE_PKG}" \
        || fatal "${EXIT_PKG_VALIDATE}" "the ticket stapled to ${RELEASE_PKG} does not validate"
    # --type install is what Installer decides when the package is opened; the default type
    # answers about an executable and passes a package Gatekeeper refuses.
    spctl --assess --type install --verbose=2 "${RELEASE_PKG}" \
        || fatal "${EXIT_PKG_GATEKEEPER}" "Gatekeeper refuses ${RELEASE_PKG}"
fi
rm -rf "${PKG_WORK}"
echo "$(stamp) ${RELEASE_PKG}"

# --local ends here: a signed, notarized and stapled build and its archives, published nowhere.
if [ "${LOCAL}" = 1 ]; then
    echo
    echo "$(stamp) local build finished ${RELEASE_NAME}; nothing uploaded, tagged or released"
    echo "  zip      ${RELEASE_ZIP}"
    [ -n "${RELEASE_DMG}" ] && echo "  dmg      ${RELEASE_DMG}"
    echo "  pkg      ${RELEASE_PKG}"
    exit 0
fi

# 7. The live feed, so earlier entries are kept. Only 404 is a bucket with no feed yet, R2's
# answer for a missing object, so the feed starts empty. A 403 is a refusal, not an absence: a
# front end denying the request to a feed that exists would have this run publish a feed with the
# new item alone and drop every earlier one. So 403 and every other status stop the run. The query
# string is a cache key Cloudflare has not seen, so the copy read is the bucket's and not one
# cached for up to max-age.
FEED="${RELEASE_DIR}/${FEED_NAME}"
FEED_STATUS="$(curl -q --silent --show-error --proto '=https' --max-time 60 --output "${FEED}" \
    --write-out '%{http_code}' "${FEED_URL}?release=$(date -u +%Y%m%d%H%M%S)")" \
    || fatal "${EXIT_FEED_FETCH}" "could not fetch ${FEED_URL}"
case "${FEED_STATUS}" in
    200) echo "$(stamp) fetched the live ${FEED_URL}" ;;
    404)
        rm -f "${FEED}" || fatal "${EXIT_FEED_EMPTY}" "could not remove the 404 answer's body at ${FEED}"
        echo "$(stamp) ${FEED_URL} answered 404: starting an empty feed" ;;
    *) fatal "${EXIT_FEED_STATUS}" "${FEED_URL} answered ${FEED_STATUS}; only 404 is an empty feed" ;;
esac
"${PYTHON}" "${REPO_ROOT}/tools/release_feed.py" --key "${UPDATE_KEY_FILE}" --archive "${RELEASE_ZIP}" \
    --url "https://${RELEASE_DOMAIN}/${ZIP_OBJECT}" --feed "${FEED}" --notes "${NOTES}" \
    || fatal "${EXIT_FEED_WRITE}" "release_feed.py could not write ${FEED}"

# The pointer the latest redirect reads: paths on the bucket's own host, so the redirect can be
# served from this host or another. With --no-dmg it names no dmg, and the redirect then answers
# 404 for the dmg rather than send anyone to the previous release's. Every release has a pkg.
POINTER="${RELEASE_DIR}/${POINTER_NAME}"
POINTER_DMG="null"
[ -n "${RELEASE_DMG}" ] && POINTER_DMG="\"/${DMG_OBJECT}\""
printf '{"version": "%s", "build": "%s", "zip": "/%s", "dmg": %s, "pkg": "/%s"}\n' \
    "${VERSION}" "${BUILD}" "${ZIP_OBJECT}" "${POINTER_DMG}" "${PKG_OBJECT}" >"${POINTER}" \
    || fatal "${EXIT_POINTER_WRITE}" "could not write ${POINTER}"

# 8. The uploads, in two groups around the tag and the GitHub release. First the versioned
# archives: the zip, the disk image and the package. Then, after the GitHub release has them, the
# objects a reader follows to them: the root copies Downtimer.dmg and Downtimer.pkg, the pointer,
# and the feed last. So anyone who reads the pointer or the feed, the app and AutoPkg recipes
# included, finds the build whole: its archives on R2 and its GitHub release with its assets.
# Each upload is printed in full, and run only after Return, under the object key it names. The
# codes of the second group are added after the release step, where the ladder reaches them.
UPLOAD_FILES=("${RELEASE_ZIP}")
UPLOAD_TYPES=(application/zip)
UPLOAD_CACHES=("${ARCHIVE_CACHE}")
UPLOAD_CODES=("${EXIT_UPLOAD_ZIP}")
UPLOAD_OBJECTS=("${ZIP_OBJECT}")
if [ -n "${RELEASE_DMG}" ]; then
    UPLOAD_FILES+=("${RELEASE_DMG}")
    UPLOAD_TYPES+=(application/x-apple-diskimage)
    UPLOAD_CACHES+=("${ARCHIVE_CACHE}")
    UPLOAD_CODES+=("${EXIT_UPLOAD_DMG}")
    UPLOAD_OBJECTS+=("${DMG_OBJECT}")
fi
UPLOAD_FILES+=("${RELEASE_PKG}")
UPLOAD_TYPES+=(application/octet-stream)
UPLOAD_CACHES+=("${ARCHIVE_CACHE}")
UPLOAD_CODES+=("${EXIT_UPLOAD_PKG}")
UPLOAD_OBJECTS+=("${PKG_OBJECT}")
# The index of the first upload after the GitHub release.
LATE_UPLOADS=${#UPLOAD_OBJECTS[@]}
if [ -n "${RELEASE_DMG}" ]; then
    UPLOAD_FILES+=("${RELEASE_DMG}")
    UPLOAD_TYPES+=(application/x-apple-diskimage)
    UPLOAD_CACHES+=("${ALIAS_CACHE}")
    UPLOAD_OBJECTS+=("${DMG_ALIAS_NAME}")
fi
UPLOAD_FILES+=("${RELEASE_PKG}" "${POINTER}" "${FEED}")
UPLOAD_TYPES+=(application/octet-stream application/json application/xml)
UPLOAD_CACHES+=("${ALIAS_CACHE}" "${POINTER_CACHE}" "${FEED_CACHE}")
UPLOAD_OBJECTS+=("${PKG_ALIAS_NAME}" "${POINTER_OBJECT}" "${FEED_NAME}")
upload_command() {
    UPLOAD_COMMAND=("${WRANGLER}" r2 object put "${RELEASE_BUCKET}/${UPLOAD_OBJECTS[$1]}"
        --file "${UPLOAD_FILES[$1]}" --content-type "${UPLOAD_TYPES[$1]}"
        --cache-control "${UPLOAD_CACHES[$1]}" --remote)
}

# The tag's commands, printable: gh api names the host, since the operator's shell has no GH_HOST
# from this script, and the ref's command reads the tag object's sha from the shell variable the
# first one sets.
TAG_OBJECT_COMMAND=(gh api --hostname "${GITHUB_HOST}" "repos/${GITHUB_REPO}/git/tags" -f "tag=${TAG}"
    -f "message=Downtimer ${VERSION} (${BUILD})" -f "object=${COMMIT}" -f type=commit --jq .sha)
printf -v TAG_OBJECT_LINE '%q ' "${TAG_OBJECT_COMMAND[@]}"
TAG_OBJECT_LINE="TAG_OBJECT=\"\$(${TAG_OBJECT_LINE% })\""
printf -v TAG_REF_LINE '%q ' gh api --hostname "${GITHUB_HOST}" "repos/${GITHUB_REPO}/git/refs" \
    -f "ref=refs/tags/${TAG}"
TAG_REF_LINE="${TAG_REF_LINE}-f sha=\"\$TAG_OBJECT\""
printf -v TAG_READ_LINE '%q ' gh api --hostname "${GITHUB_HOST}" \
    "repos/${GITHUB_REPO}/git/ref/tags/${TAG}" --jq '.object.type + " " + .object.sha'
TAG_READ_LINE="${TAG_READ_LINE% }"
# The recovery file's lines are pasted into the operator's shell, zsh with interactivecomments off,
# so none is a comment and none holds an unpaired quote: its first line says what it is, as an echo
# without an apostrophe, and each group a failure must stop ends its lines with &&.
RECOVERY_TITLE="echo 'Downtimer ${VERSION} (${BUILD}), built commit ${COMMIT}, tag ${TAG}: docs/releasing.md names the lines to run for each exit'"
# Before the release, the tag must be an annotated tag object naming the commit: --verify-tag asks
# only that a tag of the name exists.
printf -v TAG_TARGET_COMMAND '%q ' gh api --hostname "${GITHUB_HOST}"
# In a shell where an archive's upload line failed, the lines after them do nothing; a fresh
# shell, where the steps from the tag on are finished, has no UPLOAD_FAILED.
UPLOADS_DONE='[ -z "${UPLOAD_FAILED-}" ] &&'
# gh release create makes a draft, uploads the archives, then publishes it: one stopped between
# leaves a draft, which gh release view finds. The last line finishes a draft: the archives again,
# replacing any half-uploaded, then published.
printf -v RELEASE_VIEW_LINE '%q ' gh release view "${TAG}" --repo "${GITHUB_HOST}/${GITHUB_REPO}" --json isDraft,assets
RELEASE_VIEW_LINE="${RELEASE_VIEW_LINE% }"
printf -v DRAFT_READ '%q ' gh release view "${TAG}" --repo "${GITHUB_HOST}/${GITHUB_REPO}" --json isDraft --jq .isDraft
printf -v DRAFT_UPLOAD '%q ' gh release upload "${TAG}" "${RELEASE_ASSET_NAMES[@]}" --repo "${GITHUB_HOST}/${GITHUB_REPO}" --clobber
printf -v DRAFT_UPLOAD '(cd %q && %s) ' "${RELEASE_DIR}" "${DRAFT_UPLOAD% }"
printf -v DRAFT_PUBLISH '%q ' gh release edit "${TAG}" --repo "${GITHUB_HOST}/${GITHUB_REPO}" --draft=false
DRAFT_FINISH_LINE="[ \"\$(${DRAFT_READ% })\" = true ] && ${DRAFT_UPLOAD}&& ${DRAFT_PUBLISH% }"
TAG_CHECK_LINE="{ TAG_REF=\"\$(${TAG_READ_LINE})\" && [ \"\${TAG_REF%% *}\" = tag ] && [ \"\$(${TAG_TARGET_COMMAND}repos/${GITHUB_REPO}/git/tags/\"\${TAG_REF#* }\" --jq .object.sha)\" = ${COMMIT} ] || { echo 'STOP: the tag ${TAG} on GitHub is not an annotated tag naming ${COMMIT}, so no release is made' >&2; false; }; }"

# The recovery file, written after the first upload's Return and before it runs: from then on a
# run with this build number is refused (the archive may be there), so a stop is finished by hand
# from build/release, with the commands below and the commit that was built. The feed's upload
# removes it.
# The uploads after the release run only once it is published: in a shell where an archive's upload
# failed they do nothing, and otherwise they wait on gh's answer that the release is no draft.
RELEASE_PUBLISHED="[ \"\$(${DRAFT_READ% })\" = false ]"
write_recovery() {
    local index last UPLOAD_COMMAND contents line partial="${RELEASE_DIR}/recovery.txt.partial"
    last=$((${#UPLOAD_OBJECTS[@]} - 1))
    contents="${RECOVERY_TITLE}"$'\n'
    for index in "${!UPLOAD_OBJECTS[@]}"; do
        if [ "${index}" = "${LATE_UPLOADS}" ]; then
            contents+="${TAG_READ_LINE}"$'\n'"${UPLOADS_DONE} ${TAG_OBJECT_LINE} &&"$'\n'"${TAG_REF_LINE}"$'\n'
            contents+="${RELEASE_VIEW_LINE}"$'\n'"${UPLOADS_DONE} ${TAG_CHECK_LINE} &&"$'\n'"${RECOVERY}"$'\n'
            contents+="${UPLOADS_DONE} ${TAG_CHECK_LINE} && ${DRAFT_FINISH_LINE}"$'\n'
            contents+="${UPLOADS_DONE} ${RELEASE_PUBLISHED} &&"$'\n'
        fi
        upload_command "${index}"
        printf -v line '(cd %q && ' "${RELEASE_DIR}"
        contents+="${line}"
        printf -v line '%q ' "${UPLOAD_COMMAND[@]}"
        contents+="${line}"
        # The last archive sets UPLOAD_FAILED when any before it failed, and clears it when all
        # ran, so the tag, release and later lines run only after every archive.
        if [ "${index}" = $((LATE_UPLOADS - 1)) ]; then
            contents+=$') && UPLOAD_FAILED= || UPLOAD_FAILED=1\n'
        elif [ "${index}" = "${last}" ]; then
            contents+=$')\n'
        else
            contents+=$') &&\n'
        fi
    done
    # Written whole beside it, then renamed into place, so recovery.txt is never half written.
    if ! printf '%s' "${contents}" >"${partial}" || ! mv -f "${partial}" "${RELEASE_DIR}/recovery.txt"; then
        rm -f "${partial}" 2>/dev/null || true
        fatal "${UPLOAD_CODES[0]}" "nothing uploaded, since ${RELEASE_DIR}/recovery.txt could not be written"
    fi
    RECOVERY_FILE="${RELEASE_DIR}/recovery.txt"
    echo "$(stamp) wrote the commands that finish this release, should it stop, to ${RECOVERY_FILE}"
}

# One upload, by its index: printed, then run after Return; a dry run prints it alone.
upload_one() {
    local index="$1" object failure not_uploaded uploaded
    upload_command "${index}"
    object="${UPLOAD_OBJECTS[$index]}"
    failure="${UPLOAD_CODES[$index]}"
    echo
    printf '%q ' "${UPLOAD_COMMAND[@]}"
    echo
    if [ "${DRY_RUN}" = 1 ]; then
        echo "$(stamp) dry run: not uploaded"
        return 0
    fi
    # From the second upload on, the earlier ones are on R2 and the recovery file is written, so a
    # stop names what is up already and where the rest is.
    not_uploaded="nothing uploaded"
    if [ "${index}" != 0 ]; then
        printf -v uploaded '%s, ' "${UPLOAD_OBJECTS[@]:0:${index}}"
        not_uploaded="${object} not uploaded; on R2 already: ${uploaded%, }"
        [ "${index}" -lt "${LATE_UPLOADS}" ] \
            || not_uploaded+="; the tag ${TAG} and its GitHub release are made"
        not_uploaded+="; ${RECOVERY_FILE} has the commands that finish the release"
    fi
    confirm "Return to upload ${object}, anything else to stop: " "${failure}" \
        "no confirmation for ${object}; ${not_uploaded}"
    # The first upload commits this build number, so the token must outlive the run's GitHub
    # steps and the checks that would refuse its tag are asked again after its Return: the prompt
    # can wait any length of time.
    if [ "${index}" = 0 ]; then
        token_lasts "${TOKEN_STEP_MARGIN_SECONDS}" \
            || fatal "${failure}" "${not_uploaded}, since gh's token for ${GITHUB_HOST} expires within ${TOKEN_STEP_MARGIN_SECONDS} seconds (${TOKEN_LEFT} left); run gh auth login, then run again"
        on_main && contained=0 || contained=$?
        [ "${contained}" = 0 ] \
            || fatal "${failure}" "${not_uploaded}, since GitHub's main no longer shows ${COMMIT:0:8}, or could not be asked: ${GH_ANSWER}"
        read_tag && found=0 || found=$?
        [ "${found}" = 1 ] \
            || fatal "${failure}" "${not_uploaded}, since GitHub has a tag ${TAG} now, or could not be asked: ${GH_ANSWER}"
    fi
    [ "${index}" != 0 ] || write_recovery
    trap 'echo >&2; fatal "${failure}" "interrupted while ${object} was uploaded, so it may be on R2"' INT
    (cd "${RELEASE_DIR}" && "${UPLOAD_COMMAND[@]}") \
        || fatal "${failure}" "the upload of ${UPLOAD_FILES[$index]} as ${object} failed"
    trap - INT
    echo "$(stamp) uploaded ${object}"
}
for ((index = 0; index < LATE_UPLOADS; index++)); do
    upload_one "${index}"
done

# 9. The tag and the GitHub release, after the archives and before the pointer and the feed, so
# neither names a build whose GitHub release is not there yet. The tag is made on GitHub through its API, with gh's own token, never pushed with
# git: a push uses git's credentials, which can prompt, and goes wherever origin's push URLs say.
# It is annotated, on the commit that was built: a tag object, then the ref naming it. The
# checks are asked again after Return, since the prompt can wait for any length of time. The
# release is made from that tag (--verify-tag, so gh never makes one of its own), with the
# archives a person downloads attached so GitHub counts their downloads too.
echo
echo "${TAG_OBJECT_LINE}"
echo "${TAG_REF_LINE}"
if [ "${DRY_RUN}" = 1 ]; then
    echo "$(stamp) dry run: no tag made"
else
    confirm "Return to make the tag ${TAG} on GitHub, anything else to stop: " "${EXIT_TAG_CREATE}" \
        "no confirmation for the tag ${TAG}; no tag made, and the archives are on R2, named by no pointer or feed yet"
    token_lasts "${TOKEN_STEP_MARGIN_SECONDS}" \
        || fatal "${EXIT_TAG_CREATE}" "no tag made, since gh's token for ${GITHUB_HOST} expires within ${TOKEN_STEP_MARGIN_SECONDS} seconds or its expiry could not be read (${TOKEN_LEFT}); run gh auth login, then finish from the recovery file"
    on_main && contained=0 || contained=$?
    [ "${contained}" = 0 ] \
        || fatal "${EXIT_TAG_CREATE}" "no tag made, since GitHub's main no longer shows ${COMMIT:0:8}: ${GH_ANSWER}"
    read_tag && found=0 || found=$?
    [ "${found}" = 1 ] \
        || fatal "${EXIT_TAG_CREATE}" "no tag made, since GitHub has a tag ${TAG} now, or could not be asked: ${GH_ANSWER}"
    # A Ctrl-C while GitHub is asked waits for gh, then stops with the step's code and its line.
    trap 'echo >&2; fatal "${EXIT_TAG_CREATE}" "interrupted while the tag ${TAG} was being made, so it may be on GitHub; read it first"' INT
    ask_github "${TAG_OBJECT_COMMAND[@]:4}" \
        || fatal "${EXIT_TAG_CREATE}" "GitHub made no tag object for ${TAG}: ${GH_ANSWER}"
    TAG_OBJECT="${GH_ANSWER}"
    ask_github "repos/${GITHUB_REPO}/git/refs" -f "ref=refs/tags/${TAG}" -f "sha=${TAG_OBJECT}" \
        || fatal "${EXIT_TAG_CREATE}" "GitHub made no ref for the tag object ${TAG_OBJECT}: ${GH_ANSWER}. The ref may have been made all the same: read the tag with the recovery file's tag read, make it with its two tag lines when that answers Not Found, then make the release, as docs/releasing.md's row for this exit says"
    trap 'echo >&2; fatal "${EXIT_TAG_VERIFY}" "interrupted after the tag ${TAG} was made; it is on GitHub"' INT
    echo "$(stamp) made the tag ${TAG} on GitHub"
    echo "If this run stops before its release, ${RECOVERY_FILE} has the commands that check the tag and make the release"
    # Read back, with a few tries while it cannot be read, GitHub's 404 included, since a ref just
    # made can take a moment to read; a tag that is read is judged at once.
    trap 'echo >&2; fatal "${EXIT_TAG_VERIFY}" "interrupted while the tag ${TAG} was read back; it is on GitHub"' INT
    for attempt in 1 2 3; do
        read_tag && found=0 || found=$?
        [ "${found}" != 0 ] && [ "${attempt}" != 3 ] && { sleep 2; continue; }
        break
    done
    # The trap stays through the judgements; the release's prompt replaces it. Neither stop names a
    # bare release command, since --verify-tag asks only that a tag of the name exists: the
    # recovery file's release line runs only after its tag check passes.
    [ "${found}" = 0 ] \
        || fatal "${EXIT_TAG_VERIFY}" "the tag ${TAG} was made on GitHub and could not be read back: ${GH_ANSWER}. No release made; the recovery file's tag check and the release line after it make the release once the tag names ${COMMIT:0:8}"
    [ "${TAG_TYPE}" = tag ] && [ "${TAGGED}" = "${COMMIT}" ] \
        || fatal "${EXIT_TAG_VERIFY}" "the tag ${TAG} on GitHub is a ${TAG_TYPE} naming ${TAGGED}, not an annotated tag naming ${COMMIT}; no release made. Remove it with gh api --hostname ${GITHUB_HOST} -X DELETE repos/${GITHUB_REPO}/git/refs/tags/${TAG}"
    echo "$(stamp) the tag ${TAG} on GitHub names ${COMMIT:0:8}"
fi
echo
echo "${RECOVERY}"
if [ "${DRY_RUN}" = 1 ]; then
    echo "$(stamp) dry run: no GitHub release created"
else
    confirm "Return to create the GitHub release ${TAG}, anything else to stop: " "${EXIT_GITHUB_RELEASE}" \
        "no confirmation for the GitHub release ${TAG}; the tag is on GitHub, and the command above makes the release"
    token_lasts "${TOKEN_STEP_MARGIN_SECONDS}" \
        || fatal "${EXIT_GITHUB_RELEASE}" "no release made, since gh's token for ${GITHUB_HOST} expires within ${TOKEN_STEP_MARGIN_SECONDS} seconds or its expiry could not be read (${TOKEN_LEFT}); run gh auth login, then make the release with the command above"
    read_tag && found=0 || found=$?
    case "${found}" in
        1) fatal "${EXIT_GITHUB_RELEASE}" "no release made, since the tag ${TAG} is gone from GitHub; make it with the recovery file's two tag lines, then the release" ;;
        2) fatal "${EXIT_GITHUB_RELEASE}" "no release made, since the tag ${TAG} could not be read (${GH_ANSWER}); read it with ${TAG_READ_LINE} before anything else" ;;
    esac
    [ "${TAG_TYPE}" = tag ] && [ "${TAGGED}" = "${COMMIT}" ] \
        || fatal "${EXIT_GITHUB_RELEASE}" "no release made, since the tag ${TAG} on GitHub is a ${TAG_TYPE} naming ${TAGGED}, not an annotated tag naming ${COMMIT}; remove it with gh api --hostname ${GITHUB_HOST} -X DELETE repos/${GITHUB_REPO}/git/refs/tags/${TAG}, then make it with the recovery file's two tag lines, then the release"
    for asset in "${RELEASE_ASSETS[@]}"; do
        [ -f "${asset}" ] \
            || fatal "${EXIT_GITHUB_RELEASE}" "no release made, since ${asset}, one of its archives, is missing"
    done
    trap 'echo >&2; fatal "${EXIT_GITHUB_RELEASE}" "interrupted while gh release create ran, so the release, or a draft of it, may exist; see with ${RELEASE_VIEW_LINE}, and docs/releasing.md says how to finish or delete a draft"' INT
    (cd "${RELEASE_DIR}" && gh_with_token "${GITHUB_COMMAND[@]:1}") \
        || fatal "${EXIT_GITHUB_RELEASE}" "gh could not create the release ${TAG}; the tag is on GitHub, and the release is made with: ${RECOVERY}"
    trap 'echo >&2; fatal "${EXIT_GITHUB_RELEASE}" "interrupted while the release ${TAG} was checked; it was made: check it with ${RELEASE_VIEW_LINE} and ${TAG_READ_LINE}"' INT
    echo "$(stamp) created the GitHub release ${TAG}"
    # gh publishes the release after its archives, so a published one is whole, and --verify-tag
    # asks only that a tag of the name exists, so the tag is read once more. Both are read with a
    # few tries, since a failed read says nothing either way: only a confirmed draft or a confirmed
    # change of tag is reported as one.
    for attempt in 1 2 3; do
        drafted=0
        # stderr apart, as ask_github keeps it, so a warning never reads as the answer.
        # Its draft state on the first line, then the name of each archive attached.
        VIEWED="$(gh_with_token release view "${TAG}" --repo "${GITHUB_HOST}/${GITHUB_REPO}" --json isDraft,assets \
            --jq '.isDraft, .assets[].name' 2>"${GH_ERRORS}")" || { drafted=2; VIEWED="$(cat "${GH_ERRORS}")"; }
        DRAFT="${VIEWED%%$'\n'*}"
        read_tag && found=0 || found=$?
        { [ "${drafted}" = 2 ] || [ "${found}" != 0 ]; } && [ "${attempt}" != 3 ] && { sleep 2; continue; }
        break
    done
    # The trap stays through the judgements and the recovery file's removal.
    [ "${drafted}" != 2 ] && [ "${found}" = 0 ] \
        || fatal "${EXIT_GITHUB_RELEASE}" "the release ${TAG} was made, and GitHub could not be asked whether it is published and its tag unchanged (${DRAFT}; ${GH_ANSWER}). Check with ${RELEASE_VIEW_LINE} and ${TAG_READ_LINE}; the recovery file is kept"
    [ "${DRAFT}" = false ] \
        || fatal "${EXIT_GITHUB_RELEASE}" "the release ${TAG} is a draft (isDraft: ${DRAFT}). Finish it with ${DRAFT_UPLOAD}and ${DRAFT_PUBLISH% }, or delete it with gh release delete ${TAG} --repo ${GITHUB_HOST}/${GITHUB_REPO} --yes and make it again; the recovery file is kept"
    [ "${TAG_TYPE}" = tag ] && [ "${TAGGED}" = "${COMMIT}" ] \
        || fatal "${EXIT_GITHUB_RELEASE}" "the release ${TAG} was made, and the tag on GitHub is no longer an annotated tag naming ${COMMIT} (${GH_ANSWER}). Delete both with gh release delete ${TAG} --repo ${GITHUB_HOST}/${GITHUB_REPO} --yes and gh api --hostname ${GITHUB_HOST} -X DELETE repos/${GITHUB_REPO}/git/refs/tags/${TAG}, then make the tag and the release as the recovery file says"
    # Every archive the run attached must be on the published release.
    attached=$'\n'"${VIEWED#*$'\n'}"$'\n'
    missing=""
    for name in "${RELEASE_ASSET_NAMES[@]}"; do
        [[ "${attached}" == *$'\n'"${name}"$'\n'* ]] || missing+="${name} "
    done
    [ -z "${missing}" ] \
        || fatal "${EXIT_GITHUB_RELEASE}" "the release ${TAG} is published without ${missing% }. Attach the archives with ${DRAFT_UPLOAD% }; the recovery file is kept"
    trap - INT
fi

# 10. The second group of uploads, once the release is published: the root copies, the pointer,
# then the feed, which makes the build live. The feed's upload ends the release, so it removes the
# recovery file.
[ -z "${RELEASE_DMG}" ] || UPLOAD_CODES+=("${EXIT_UPLOAD_DMG_ALIAS}")
UPLOAD_CODES+=("${EXIT_UPLOAD_PKG_ALIAS}" "${EXIT_UPLOAD_POINTER}" "${EXIT_UPLOAD_FEED}")
for ((index = LATE_UPLOADS; index < ${#UPLOAD_OBJECTS[@]}; index++)); do
    upload_one "${index}"
done
if [ "${DRY_RUN}" != 1 ]; then
    trap 'echo >&2; fatal "${EXIT_UPLOAD_FEED}" "interrupted while the recovery file was removed; the release is finished, so remove ${RELEASE_DIR}/recovery.txt by hand if it is there"' INT
    finished="${RECOVERY_FILE}"
    RECOVERY_FILE=""
    rm -f "${finished}" \
        || fatal "${EXIT_UPLOAD_FEED}" "the release ${TAG} is finished, and ${finished} could not be removed; remove it by hand, since no run starts while it is there"
    trap - INT
fi

echo
echo "$(stamp) $([ "${DRY_RUN}" = 1 ] && echo 'dry run finished' || echo 'released') ${RELEASE_NAME}"
echo "  feed     ${FEED_URL}"
echo "  archive  https://${RELEASE_DOMAIN}/${ZIP_OBJECT}"
echo "  pointer  https://${RELEASE_DOMAIN}/${POINTER_OBJECT}"
if [ -n "${RELEASE_DMG}" ]; then
    echo "  download https://${RELEASE_DOMAIN}/${DMG_OBJECT}"
    echo "  newest   https://${RELEASE_DOMAIN}/${DMG_ALIAS_NAME}"
fi
echo "  install  https://${RELEASE_DOMAIN}/${PKG_OBJECT}"
echo "  newest   https://${RELEASE_DOMAIN}/${PKG_ALIAS_NAME}"
echo "  tag      ${TAG} on ${COMMIT:0:8}"
echo "  release  https://${GITHUB_HOST}/${GITHUB_REPO}/releases/tag/${TAG}"
exit 0
