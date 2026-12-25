#!/bin/bash
# The operator's release: build signed, notarize and staple the app, zip it, optionally wrap it in
# a notarized disk image for a first download, sign the zip into the update feed (index.xml), and
# upload the archives under releases/<version>/<build>/, the disk image again as the splash page's
# stable Downtimer.dmg, the releases/latest.json pointer, and then the feed to the nightly R2
# bucket. Run by hand and by nothing else:
# no check, agent or test runs the upload half. Every upload is printed in full and waits for
# Return. README.md, "Publishing an update", has the control flow and the exit codes.
#
#   SIGNING_IDENTITY="Developer ID Application: …" NOTARY_PROFILE=downtimer \
#       UPDATE_KEY_FILE=~/keys/downtimer-ed25519 tools/release.sh
#   tools/release.sh --dry-run        # ad hoc, no notarization, no upload
set -euo pipefail

usage() {
    cat <<'USAGE'
usage: tools/release.sh [--dry-run] [--no-dmg] [--help]

Builds, notarizes and staples Downtimer.app, zips it as Downtimer-<version>-<build>.zip, wraps
it in a notarized Downtimer-<version>-<build>.dmg for a first download, signs the zip into
index.xml (keeping the live feed's earlier entries), writes releases/latest.json naming both,
then prints each upload and runs it after Return: the zip and the dmg under
releases/<version>/<build>/, the same dmg again as Downtimer.dmg (the download the splash page
at downtimer.jp.net links, cached for 300 seconds), releases/latest.json, then index.xml.

  --dry-run   everything up to the uploads, with an ad hoc build, no notarization, a throwaway
              update key unless UPDATE_KEY_FILE is set, and the uploads printed but not run
  --no-dmg    no disk image, so no second notarization round and no Downtimer.dmg upload;
              latest.json names no dmg, and the feed never names one
  --help      this text

Run it from inside the downtimer checkout. It refuses a directory with a wrangler config in it
or above it, and a dirty tree unless ALLOW_DIRTY=1.

Settings, from the environment:
  SIGNING_IDENTITY   Developer ID Application identity (required unless --dry-run)
  NOTARY_PROFILE     notarytool keychain profile (required unless --dry-run)
  UPDATE_KEY_FILE    Ed25519 private key file for release_feed.py (required unless --dry-run)
  UPDATE_PUBLIC_KEY  optional; must match UPDATE_KEY_FILE's public half when set
  RELEASE_BUCKET     R2 bucket (default: downtimer-uwotm8s, the nightly channel)
  RELEASE_DOMAIN     the bucket's custom domain (default: upd8s.downtimer.jp.net)
  WRANGLER           the wrangler executable (unset: a path on the maintainer's Mac)
  PYTHON             interpreter for release_feed.py (default: /usr/local/bin/managed_python3)
  ALLOW_DIRTY        1 to release from a tree with uncommitted changes (marked -mod)
USAGE
}

# Fatal exits, ascending in the order the run can first reach them. 64 (sysexits' EX_USAGE) is
# outside the ladder because nothing has been attempted. tests/test_release_script.py holds these
# contiguous and the README's table equal to them.
EXIT_OUTSIDE_REPO=1
EXIT_WRANGLER_CONFIG=2
EXIT_DIRTY_TREE=3
EXIT_SETTING_MISSING=4
EXIT_NO_WRANGLER=5
EXIT_RELEASE_SETUP=6
EXIT_KEY=7
EXIT_BUILD=8
EXIT_BUILT_APP=9
EXIT_ZIP=10
EXIT_APP_SUBMIT=11
EXIT_APP_NOT_ACCEPTED=12
EXIT_APP_STAPLE=13
EXIT_APP_VALIDATE=14
EXIT_APP_GATEKEEPER=15
EXIT_RELEASE_ZIP=16
EXIT_DMG_CREATE=17
EXIT_DMG_VERIFY=18
EXIT_DMG_SIGN=19
EXIT_DMG_SUBMIT=20
EXIT_DMG_NOT_ACCEPTED=21
EXIT_DMG_STAPLE=22
EXIT_DMG_VALIDATE=23
EXIT_DMG_GATEKEEPER=24
EXIT_FEED_FETCH=25
EXIT_FEED_EMPTY=26
EXIT_FEED_STATUS=27
EXIT_FEED_WRITE=28
EXIT_POINTER_WRITE=29
EXIT_UPLOAD_ZIP=30
EXIT_UPLOAD_DMG=31
EXIT_UPLOAD_DMG_ALIAS=32
EXIT_UPLOAD_POINTER=33
EXIT_UPLOAD_FEED=34
EXIT_USAGE=64

DRY_RUN=0
DMG=1
for argument in "$@"; do
    case "${argument}" in
        --dry-run) DRY_RUN=1 ;;
        --no-dmg) DMG=0 ;;
        -h | --help) usage; exit 0 ;;
        *) usage >&2; exit "${EXIT_USAGE}" ;;
    esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
RELEASE_DIR="${REPO_ROOT}/build/release"
APP="${REPO_ROOT}/build/Downtimer.app"
# The nightly channel. Stable will be its own bucket on updates.downtimer.jp.net, and a build
# reads one feed, so a release goes to one channel at a time.
RELEASE_BUCKET="${RELEASE_BUCKET:-downtimer-uwotm8s}"
RELEASE_DOMAIN="${RELEASE_DOMAIN:-upd8s.downtimer.jp.net}"
FEED_NAME="index.xml"
FEED_URL="https://${RELEASE_DOMAIN}/${FEED_NAME}"
# WRANGLER, the wrangler executable (unset: a path on the maintainer's Mac): nothing is installed,
# and a wrangler found on PATH could be any version. Run from build/release, inside this repo, which
# has no wrangler config.
WRANGLER="${WRANGLER:-${HOME}/Documents/GitHub/7bridge/web/node_modules/.bin/wrangler}"
PYTHON="${PYTHON:-/usr/local/bin/managed_python3}"
SIGNING_IDENTITY="${SIGNING_IDENTITY:-}"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"
UPDATE_KEY_FILE="${UPDATE_KEY_FILE:-}"
UPDATE_PUBLIC_KEY="${UPDATE_PUBLIC_KEY:-}"
ALLOW_DIRTY="${ALLOW_DIRTY:-0}"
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
# The splash page's download, the newest disk image under a name that never changes, so a release
# never redeploys the page. Its content changes with every release, so it is cached like the feed.
DMG_ALIAS_NAME="Downtimer.dmg"
DMG_ALIAS_CACHE="max-age=300"

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }
fatal() { echo "FATAL: $2" >&2; exit "$1"; }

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
# release. "Could not tell" is refused as well, since it is not "clean".
if ! TREE_STATE="$(git -C "${REPO_ROOT}" status --porcelain 2>&1)"; then
    fatal "${EXIT_DIRTY_TREE}" "could not read the tree's state: ${TREE_STATE}"
fi
if [ -n "${TREE_STATE}" ] && [ "${ALLOW_DIRTY}" != 1 ]; then
    echo "${TREE_STATE}" >&2
    fatal "${EXIT_DIRTY_TREE}" "the tree has uncommitted changes, so the build would be -mod; commit, or set ALLOW_DIRTY=1"
fi
if [ "${DRY_RUN}" != 1 ]; then
    for setting in SIGNING_IDENTITY NOTARY_PROFILE UPDATE_KEY_FILE; do
        [ -n "${!setting}" ] || fatal "${EXIT_SETTING_MISSING}" "${setting} is unset; --help lists the settings"
    done
    # Checked before the build, so a missing wrangler costs nothing and never strands a
    # notarized build with nowhere to go.
    [ -x "${WRANGLER}" ] || fatal "${EXIT_NO_WRANGLER}" "no wrangler at ${WRANGLER}; set WRANGLER"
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
trap 'rmdir "${RELEASE_LOCK}" 2>/dev/null || true' EXIT

echo "$(stamp) release to ${RELEASE_BUCKET} at ${FEED_URL}$([ "${DRY_RUN}" = 1 ] && echo ', dry run')"
{ rm -rf "${RELEASE_DIR}" && mkdir -p "${RELEASE_DIR}"; } \
    || fatal "${EXIT_RELEASE_SETUP}" "could not empty and recreate ${RELEASE_DIR}"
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
SIGNING_IDENTITY="${BUILD_IDENTITY}" UPDATE_PUBLIC_KEY="${UPDATE_PUBLIC_KEY}" \
    UPDATE_FEED_URL="${FEED_URL}" INSTALL_DIR="" "${REPO_ROOT}/build.sh" || BUILD_STATUS=$?
[ "${BUILD_STATUS}" = 0 ] || fatal "${EXIT_BUILD}" "build.sh exited ${BUILD_STATUS}; its README table says why"
# What the bundle says it is, read back rather than assumed. The marketing version's first word
# is the semver; the rest is the commit id in parentheses.
info_value() { plutil -extract "$1" raw -o - "${APP}/Contents/Info.plist" 2>/dev/null || true; }
SHORT_VERSION="$(info_value CFBundleShortVersionString)"
VERSION="${SHORT_VERSION%% *}"
BUILD="$(info_value CFBundleVersion)"
[ -n "${VERSION}" ] && [ -n "${BUILD}" ] \
    || fatal "${EXIT_BUILT_APP}" "${APP} has no CFBundleShortVersionString or CFBundleVersion"
# Both become folder names in an object key and strings in latest.json, which is written with
# printf, so anything but letters, digits, '.', '_' and '-' is refused: a '/' would nest the
# folder, and a quote would break the pointer.
for value in "${VERSION}" "${BUILD}"; do
    [[ "${value}" =~ ^[A-Za-z0-9._-]+$ ]] \
        || fatal "${EXIT_BUILT_APP}" "${APP}'s version or build '${value}' is not letters, digits, '.', '_' and '-'"
done
[ "$(info_value DowntimerUpdateFeedURL)" = "${FEED_URL}" ] \
    || fatal "${EXIT_BUILT_APP}" "${APP} does not seal ${FEED_URL} as DowntimerUpdateFeedURL"
[ "$(info_value DowntimerUpdatePublicEDKey)" = "${UPDATE_PUBLIC_KEY}" ] \
    || fatal "${EXIT_BUILT_APP}" "${APP} does not seal the update key's public half"
RELEASE_NAME="Downtimer-${VERSION}-${BUILD}"
RELEASE_FOLDER="${RELEASES_PREFIX}/${VERSION}/${BUILD}"
ZIP_OBJECT="${RELEASE_FOLDER}/${RELEASE_NAME}.zip"
DMG_OBJECT="${RELEASE_FOLDER}/${RELEASE_NAME}.dmg"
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

# The disk image for a first download: the stapled app beside a link to /Applications. ULFO is
# LZFSE, readable from macOS 10.11, under the app's floor of 13. Signed, then notarized and
# stapled on its own, since its ticket is not the app's. The feed never names it.
RELEASE_DMG=""
if [ "${DMG}" = 1 ]; then
    RELEASE_DMG="${RELEASE_DIR}/${RELEASE_NAME}.dmg"
    DMG_ROOT="${RELEASE_DIR}/dmg-root"
    { mkdir -p "${DMG_ROOT}" && ditto "${APP}" "${DMG_ROOT}/Downtimer.app" \
        && ln -s /Applications "${DMG_ROOT}/Applications"; } \
        || fatal "${EXIT_DMG_CREATE}" "could not stage ${DMG_ROOT}"
    hdiutil create -fs APFS -format ULFO -volname Downtimer -srcfolder "${DMG_ROOT}" "${RELEASE_DMG}" \
        || fatal "${EXIT_DMG_CREATE}" "hdiutil could not create ${RELEASE_DMG}"
    rm -rf "${DMG_ROOT}"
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

# 7. The live feed, so earlier entries are kept. Only 404 is a bucket with no feed yet, R2's
# answer for a missing object, so the feed starts empty. A 403 is a refusal, not an absence: a
# front end denying the request to a feed that exists would have this run publish a feed with the
# new item alone and drop every earlier one. So 403 and every other status stop the run. The query
# string is a cache key Cloudflare has not seen, so the copy read is the bucket's and not one
# cached for up to max-age.
FEED="${RELEASE_DIR}/${FEED_NAME}"
FEED_STATUS="$(curl --silent --show-error --proto '=https' --max-time 60 --output "${FEED}" \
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
    --url "https://${RELEASE_DOMAIN}/${ZIP_OBJECT}" --feed "${FEED}" \
    || fatal "${EXIT_FEED_WRITE}" "release_feed.py could not write ${FEED}"

# The pointer the latest redirect reads: paths on the bucket's own host, so the redirect can be
# served from this host or another. With --no-dmg it names no dmg, and the redirect then answers
# 404 for the dmg rather than send anyone to the previous release's.
POINTER="${RELEASE_DIR}/${POINTER_NAME}"
POINTER_DMG="null"
[ -n "${RELEASE_DMG}" ] && POINTER_DMG="\"/${DMG_OBJECT}\""
printf '{"version": "%s", "build": "%s", "zip": "/%s", "dmg": %s}\n' \
    "${VERSION}" "${BUILD}" "${ZIP_OBJECT}" "${POINTER_DMG}" >"${POINTER}" \
    || fatal "${EXIT_POINTER_WRITE}" "could not write ${POINTER}"

# 8. The uploads: archives first, so neither the pointer nor the feed ever names one that is not
# there yet, and the pointer before the feed, so the redirect is never older than the feed. Each
# is printed in full, and run only after Return, under the object key its fifth argument names.
upload() {
    local file="$1" content_type="$2" cache="$3" failure="$4" object="$5"
    local command=("${WRANGLER}" r2 object put "${RELEASE_BUCKET}/${object}" --file "${file}"
        --content-type "${content_type}" --cache-control "${cache}" --remote)
    echo
    printf '%q ' "${command[@]}"
    echo
    if [ "${DRY_RUN}" = 1 ]; then
        echo "$(stamp) dry run: not uploaded"
        return 0
    fi
    read -r -p "Return to upload ${object}, Ctrl-C to stop: " \
        || fatal "${failure}" "no confirmation for ${object}; nothing uploaded"
    (cd "${RELEASE_DIR}" && "${command[@]}") || fatal "${failure}" "the upload of ${file} as ${object} failed"
    echo "$(stamp) uploaded ${object}"
}
upload "${RELEASE_ZIP}" application/zip "${ARCHIVE_CACHE}" "${EXIT_UPLOAD_ZIP}" "${ZIP_OBJECT}"
if [ -n "${RELEASE_DMG}" ]; then
    upload "${RELEASE_DMG}" application/x-apple-diskimage "${ARCHIVE_CACHE}" "${EXIT_UPLOAD_DMG}" \
        "${DMG_OBJECT}"
    upload "${RELEASE_DMG}" application/x-apple-diskimage "${DMG_ALIAS_CACHE}" \
        "${EXIT_UPLOAD_DMG_ALIAS}" "${DMG_ALIAS_NAME}"
fi
upload "${POINTER}" application/json "${POINTER_CACHE}" "${EXIT_UPLOAD_POINTER}" "${POINTER_OBJECT}"
upload "${FEED}" application/xml "${FEED_CACHE}" "${EXIT_UPLOAD_FEED}" "${FEED_NAME}"

echo
echo "$(stamp) $([ "${DRY_RUN}" = 1 ] && echo 'dry run finished' || echo 'released') ${RELEASE_NAME}"
echo "  feed     ${FEED_URL}"
echo "  archive  https://${RELEASE_DOMAIN}/${ZIP_OBJECT}"
echo "  pointer  https://${RELEASE_DOMAIN}/${POINTER_OBJECT}"
if [ -n "${RELEASE_DMG}" ]; then
    echo "  download https://${RELEASE_DOMAIN}/${DMG_OBJECT}"
    echo "  newest   https://${RELEASE_DOMAIN}/${DMG_ALIAS_NAME}"
fi
exit 0
