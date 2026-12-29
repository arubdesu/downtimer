"""tools/release.sh, the operator's release, and what build.sh seals for it, run offline.

The script is copied into a fixture checkout, a git repository of its own with a bare repository
as its origin, with a fake build.sh and a CHANGELOG.md. Every program it reaches that could touch
the network, a keychain, GitHub or Apple's notary service (curl, hdiutil, codesign, xcrun, spctl,
wrangler and gh) is a fake on PATH that records its arguments; the fake gh plays GitHub from the
bare origin, tag creation included. git is a recording wrapper around the real one, which refuses
any command that asks or changes a remote, so the fixture's own history answers every question the
script asks of git. ditto and plutil are the real ones, since
they only read and write the fixture. Each fake answers only the question it is built for and
fails on any other, so a changed invocation fails a test instead of passing it.
"""

import datetime
import fcntl
import json
import os
import plistlib
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import termios
import time
import unittest
import xml.etree.ElementTree as ElementTree
from typing import Callable, Dict, List, Optional, Sequence, Tuple

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
)
import release_feed  # noqa: E402  pylint: disable=wrong-import-position
from git_binary import GIT  # noqa: E402  pylint: disable=wrong-import-position

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASH = "/bin/bash"
# The operator's shell, where a recovery file's lines are pasted.
ZSH = "/bin/zsh"
DOMAIN = "release.invalid"
BUCKET = "fixture-bucket"
BUILD = "20261224.0700"
RELEASE_NAME = "Downtimer-0.1.0-" + BUILD
# Where a release's archives go: one folder per version and build, never written twice.
RELEASE_FOLDER = "releases/0.1.0/" + BUILD
ZIP_OBJECT = RELEASE_FOLDER + "/" + RELEASE_NAME + ".zip"
DMG_OBJECT = RELEASE_FOLDER + "/" + RELEASE_NAME + ".dmg"
PKG_OBJECT = RELEASE_FOLDER + "/" + RELEASE_NAME + ".pkg"
TAG = "v0.1.0-" + BUILD
GITHUB_REPO = "arubdesu/downtimer"
# Return for each of the seven uploads, then the tag, then the GitHub release.
EVERY_RETURN = "\n" * 9
# A setting with this value is left out of the script's environment altogether.
UNSET = "<unset>"
# The fake build.sh: records what it was given and lays down a bundle sealing it, as build.sh does,
# stamped with the commit it was built from. Its APP_VERSION line is the one release.sh reads.
FAKE_BUILD = """#!/bin/bash
set -euo pipefail
APP_VERSION="0.1.0"                       # CFBundleShortVersionString
root="$(cd "$(dirname "$0")" && pwd)"
printf 'SIGNING_IDENTITY=%s\\nINSTALL_DIR=%s\\nUPDATE_FEED_URL=%s\\nBUILD_VERSION=%s\\n' \\
    "${SIGNING_IDENTITY}" "${INSTALL_DIR-unset}" "${UPDATE_FEED_URL}" "${BUILD_VERSION-unset}" \\
    >"${root}/build-env.txt"
printf 'GH_TOKEN=%s\\nGITHUB_TOKEN=%s\\nGIT_NO_REPLACE_OBJECTS=%s\\nGIT_NO_LAZY_FETCH=%s\\n' \\
    "${GH_TOKEN-unset}" "${GITHUB_TOKEN-unset}" "${GIT_NO_REPLACE_OBJECTS-unset}" \\
    "${GIT_NO_LAZY_FETCH-unset}" >>"${root}/build-env.txt"
[ -z "${FAKE_BUILD_EXIT:-}" ] || exit "${FAKE_BUILD_EXIT}"
commit="$(git -C "${root}" rev-parse --short=8 HEAD)"
[ -z "${FAKE_DIRTY_DURING_BUILD:-}" ] || echo "# changed during the build" >>"${root}/CHANGELOG.md"
[ -z "${FAKE_COMMIT_DURING_BUILD:-}" ] || git -C "${root}" commit -q --allow-empty -m moved
[ -z "${FAKE_HIDDEN_DURING_BUILD:-}" ] || echo "x = 1" >"${root}/daemon/late.py"
[ -z "${FAKE_ASSUME_DURING_BUILD:-}" ] || git -C "${root}" update-index --assume-unchanged build.sh
short_version="${FAKE_SHORT_VERSION-${APP_VERSION} (${commit})}"
mkdir -p "${root}/build/Downtimer.app/Contents"
cat >"${root}/build/Downtimer.app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleIdentifier</key><string>com.github.arubdesu.downtimer</string>
	<key>CFBundleShortVersionString</key><string>${short_version}</string>
	<key>CFBundleVersion</key><string>${FAKE_BUNDLE_BUILD-${BUILD_VERSION}}</string>
	<key>LSMinimumSystemVersion</key><string>13.0</string>
	<key>DowntimerUpdatePublicEDKey</key><string>${UPDATE_PUBLIC_KEY}</string>
	<key>DowntimerUpdateFeedURL</key><string>${FAKE_SEALED_FEED-${UPDATE_FEED_URL}}</string>
</dict>
</plist>
PLIST
"""
# The fixture's changelog: Unreleased, this build's section under its <version>+<build> label,
# then an earlier build's under the bare version, then the link definitions.
NIGHTLY_NOTES = """- `0.1.0 (20261224.0700)`, a nightly.

### Fixed

- The fixture's fix."""
FIRST_NOTES = "- The first build, `0.1.0 (20261220.0100)`."
CHANGELOG = """# Changelog

## [Unreleased]

### Added

- Something not released yet, `0.1.0 (20261224.0700)` excepted.

## [0.1.0+20261224.0700] - 2026-12-24

{}

## [0.1.0] - 2026-12-20

{}

[Unreleased]: https://example.invalid/
[0.1.0+20261224.0700]: https://example.invalid/nightly.dmg
[0.1.0]: https://example.invalid/first.dmg
""".format(NIGHTLY_NOTES, FIRST_NOTES)
# Each fake appends one line, its name and arguments, to $FAKE_LOG.
FAKE_HEADER = '#!/bin/bash\nprintf "%s" "${0##*/}" >>"${FAKE_LOG}"\n'
FAKE_HEADER += 'printf " %s" "$@" >>"${FAKE_LOG}"\necho >>"${FAKE_LOG}"\n'
LEAK_CHECK = (
    "for name in GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN; do\n"
    '    [ -z "${!name:-}" ] || echo "leaked ${name} to $(basename "$0")" >>"${FAKE_LOG}"\n'
    "done\n"
)
FAKES: Dict[str, str] = {
    # The clock, moved on by the seconds in $FAKE_ORIGIN.clock when a test writes it, for
    # `date -u +%s`; anything else is the real date.
    "date": """if [ "$*" = "-u +%s" ] && [ -e "${FAKE_ORIGIN:-}.clock" ]; then
    echo $(( $(/bin/date -u +%s) + $(cat "${FAKE_ORIGIN}.clock") ))
    exit 0
fi
exec /bin/date "$@"
""",
    # rm, failing on any path containing $FAKE_RM_FAIL, and saying so on the terminal and waiting,
    # for a Ctrl-C, on any path containing $FAKE_RM_SLOW.
    "rm": """case "${FAKE_RM_SLOW:-}" in
    ?*) case " $* " in
            *"${FAKE_RM_SLOW}"*) echo "fake rm: waiting" >/dev/tty; /bin/sleep 8 ;;
        esac ;;
esac
case "${FAKE_RM_FAIL:-}" in
    ?*) case " $* " in
            *"${FAKE_RM_FAIL}"*) echo "rm: Operation not permitted" >&2; exit 1 ;;
        esac ;;
esac
exec /bin/rm "$@"
""",
    # mv, failing on any path containing $FAKE_MV_FAIL.
    "mv": """case "${FAKE_MV_FAIL:-}" in
    ?*) case " $* " in
            *"${FAKE_MV_FAIL}"*) echo "mv: rename failed: Operation not permitted" >&2; exit 1 ;;
        esac ;;
esac
exec /bin/mv "$@"
""",
    # mktemp, failing on any template containing $FAKE_MKTEMP_FAIL.
    "mktemp": """case "${FAKE_MKTEMP_FAIL:-}" in
    ?*) case " $* " in
            *"${FAKE_MKTEMP_FAIL}"*) echo "mktemp: mkstemp failed: Permission denied" >&2; exit 1 ;;
        esac ;;
esac
exec /usr/bin/mktemp "$@"
""",
    # The wait between two tries at GitHub, recorded beside the log and not waited out.
    "sleep": 'echo "$*" >>"${FAKE_LOG}.sleeps"\n',
    # The real git, refusing anything that would ask or change a remote (a fetch could prompt for
    # credentials): the script reads its own checkout alone, and GitHub through gh.
    "git": """[ -z "${FAKE_GIT_FAIL:-}" ] || { echo "fatal: not a git repository" >&2; exit 128; }
for argument; do
    case "${argument}" in
        fetch | pull | push | ls-remote | remote) echo "fake git: no ${argument}" >&2; exit 97 ;;
    esac
done
exec @GIT@ "$@"
""".replace("@GIT@", GIT),
    # The archive check (--head, nothing saved) prints $FAKE_ARCHIVE_STATUS, 404 by default, or
    # fails as an unreachable host when it is "fail". The feed's fetch writes $FAKE_FEED (when
    # set) to --output and prints $FAKE_HTTP_STATUS as the status code.
    "curl": """output=""
head=""
while [ $# -gt 0 ]; do
    case "$1" in --output) output="$2"; shift ;; --head) head=1 ;; esac
    shift
done
if [ -n "${head}" ]; then
    [ "${output}" = /dev/null ] || exit 97
    [ "${FAKE_ARCHIVE_STATUS:-}" != fail ] || { echo "curl: (6) no such host" >&2; exit 6; }
    printf '%s' "${FAKE_ARCHIVE_STATUS:-404}"
    exit 0
fi
[ -n "${output}" ] || exit 97
# The check before the build, for an item of this build number, writes to a temporary file of its
# own and is answered by $FAKE_LIVE_FEED and $FAKE_LIVE_STATUS, 404 unless set.
case "${output}" in
    *downtimer-release-feed*)
        [ -z "${FAKE_LIVE_FEED:-}" ] || cp "${FAKE_LIVE_FEED}" "${output}"
        printf '%s' "${FAKE_LIVE_STATUS:-404}"
        exit 0 ;;
esac
[ -z "${FAKE_FEED:-}" ] || cp "${FAKE_FEED}" "${output}"
[ -z "${FAKE_FEED_AS_FOLDER:-}" ] || mkdir -p "${output}/kept"
printf '%s' "${FAKE_HTTP_STATUS:-404}"
""",
    # create keeps the names in its -srcfolder, the image's root, beside the log.
    "hdiutil": """case "$1" in
    create) for last; do :; done; ls -A "$9" >"${FAKE_LOG}.dmg-root"; : >"${last}" ;;
    convert) [ -f "$2" ] || exit 96
        [ -z "${FAKE_CONVERT_EXIT:-}" ] || exit "${FAKE_CONVERT_EXIT}"
        for last; do :; done; : >"${last}" ;;
    verify) exit "${FAKE_VERIFY_EXIT:-0}" ;;
    *) exit 97 ;;
esac
""",
    "codesign": 'case "$1" in --sign) exit 0 ;; *) exit 97 ;; esac\n',
    # --analyze writes a bundle list with a nested bundle, as the real one does for the checks
    # app; a build writes an empty component package.
    "pkgbuild": """for last; do :; done
case "$1" in
    --analyze) cat >"${last}" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<array><dict>
<key>BundleOverwriteAction</key><string>upgrade</string>
<key>ChildBundles</key><array><dict>
<key>BundleOverwriteAction</key><string></string>
<key>RootRelativeBundlePath</key>
<string>Applications/Downtimer.app/Contents/Helpers/Downtimer Checks.app</string>
</dict></array>
<key>RootRelativeBundlePath</key><string>Applications/Downtimer.app</string>
</dict></array>
</plist>
PLIST
    ;;
    --root) cp "${4}" "${FAKE_LOG}.component.plist"; : >"${last}" ;;
    *) exit 97 ;;
esac
""",
    # --synthesize writes what productbuild 26 writes for a --product of home, arm64 and 13.0,
    # with $FAKE_HOST_ARCHITECTURES in place of arm64 when set; --distribution keeps a copy of the
    # Distribution it was given beside the log, and writes an empty product.
    "productbuild": """for last; do :; done
case "$1" in
    --synthesize) cat >"${last}" <<XML
<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
    <pkg-ref id="com.github.arubdesu.pkg.downtimer"/>
    <options customize="never" require-scripts="false"
        hostArchitectures="${FAKE_HOST_ARCHITECTURES:-arm64}"/>
    <domains enable_localSystem="true" enable_anywhere="true" enable_currentUserHome="true"/>
    <volume-check>
        <allowed-os-versions>
            <os-version min="13.0"/>
        </allowed-os-versions>
    </volume-check>
    <choices-outline>
        <line choice="default">
            <line choice="com.github.arubdesu.pkg.downtimer"/>
        </line>
    </choices-outline>
    <choice id="default"/>
    <choice id="com.github.arubdesu.pkg.downtimer" visible="false">
        <pkg-ref id="com.github.arubdesu.pkg.downtimer"/>
    </choice>
    <pkg-ref id="com.github.arubdesu.pkg.downtimer" version="0.1.0"
        onConclusion="none">Downtimer-component.pkg</pkg-ref>
</installer-gui-script>
XML
    ;;
    --distribution) cp "$2" "${FAKE_LOG}.Distribution"; : >"${last}" ;;
    *) exit 97 ;;
esac
""",
    "productsign": """[ "$1" = --sign ] || exit 97
[ -z "${FAKE_PRODUCTSIGN_EXIT:-}" ] || exit "${FAKE_PRODUCTSIGN_EXIT}"
for last; do :; done
: >"${last}"
""",
    "xcrun": """case "$1 $2" in
    "notarytool submit")
        printf '{"id":"fixture-id","status":"%s"}' "${FAKE_NOTARY_STATUS:-Accepted}" ;;
    "notarytool log") echo "fixture log" ;;
    "stapler staple" | "stapler validate") exit 0 ;;
    *) exit 97 ;;
esac
""",
    "spctl": 'case "$1" in --assess) exit 0 ;; *) exit 97 ;; esac\n',
    # Records where it ran, and fails the upload whose arguments contain $FAKE_WRANGLER_FAIL_ON.
    "wrangler": """printf "cwd %s\\n" "$(pwd -P)" >>"${FAKE_LOG}"
case " $* " in *"${FAKE_WRANGLER_FAIL_ON:-no such object}"*) exit 1 ;; esac
""",
    # npm, answering `npm view wrangler version` with $FAKE_NPM_LATEST, and failing, as an
    # unreachable registry does, when it is unset.
    "npm": """[ "$1 $2 $3" = "view wrangler version" ] || exit 97
[ -n "${FAKE_NPM_LATEST:-}" ] || { echo "npm error code ETIMEDOUT" >&2; exit 1; }
echo "${FAKE_NPM_LATEST}"
""",
    # GitHub, played by the fixture's bare origin ($FAKE_ORIGIN), and only when GH_HOST is
    # github.com, prompts are off and, past `auth`, the token `auth token` handed over is in
    # GH_TOKEN: the active account is logged in unless $FAKE_GH_AUTH_EXIT says otherwise, its
    # classic token has the scopes $FAKE_GH_SCOPES names ("none" for no X-OAuth-Scopes header, as
    # a fine-grained token sends), and it may push unless $FAKE_GH_PUSH says otherwise. `gh api`,
    # always with --hostname github.com, answers the compare and the tag ref from the origin's own
    # refs, with gh's "(HTTP 404)" for what it lacks, and makes a tag object and its ref in the
    # origin, as GitHub's API does, unless $FAKE_GH_TAG_OBJECT_FAIL or $FAKE_GH_REF_FAIL says
    # otherwise; $FAKE_GH_TAGGED replaces the commit a tag object names, $FAKE_GH_FLAKY_READS
    # fails that many reads of a tag ref after the ref is made, $FAKE_GH_FLAKY_404 makes them 404s
    # rather than 502s, $FAKE_GH_WARN prints a warning on stderr beside every answer, and
    # $FAKE_GH_API_FAIL makes every `gh api` a 502. A release is created unless
    # $FAKE_GH_RELEASE_EXIT says otherwise. $FAKE_GH_SLOW, "tags" or "release", makes that call
    # say so on the terminal and wait, for a Ctrl-C. Nothing else is answered.
    "gh": """repo=repos/arubdesu/downtimer
origin() { @GIT@ --git-dir "${FAKE_ORIGIN}" "$@"; }
not_found() { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
unprocessable() { echo "gh: Validation Failed (HTTP 422)" >&2; exit 1; }
slow() {
    [ "${FAKE_GH_SLOW:-}" = "$1" ] || return 0
    # Armed by a test while the run waits at a prompt, so a call made before it never waits.
    [ -z "${FAKE_GH_SLOW_ARMED:-}" ] || [ -e "${FAKE_ORIGIN}.armed" ] || return 0
    touch "${FAKE_ORIGIN}.waiting"
    echo "fake gh: waiting in $1" >/dev/tty
    /bin/sleep 8
}
[ "$*" != --version ] || { echo "gh version 2.108.0 (fixture)"; exit 0; }
[ "${GH_HOST:-}" = github.com ] || { echo "fake gh: GH_HOST is '${GH_HOST:-}'" >&2; exit 96; }
[ "${GH_PROMPT_DISABLED:-}" = 1 ] || { echo "fake gh: prompts are on" >&2; exit 96; }
case "$*" in
    "auth status --active --no-refresh --hostname github.com --json hosts --show-token") ;;
    *) [ "${GH_TOKEN:-}" = fixture-token ] || { echo "fake gh: no token" >&2; exit 96; } ;;
esac
case "$1" in
    auth)
        case "$*" in
            "auth status --active --no-refresh --hostname github.com") ;;
            "auth status --active --no-refresh --hostname github.com --json hosts --show-token")
                # gh's JSON: no account when logged out; else the active account, its token, and
                # its tokenExpiresAt only when its token expires.
                [ -z "${FAKE_GH_AUTH_EXIT:-}" ] || { echo '{"hosts": {}}'; exit 0; }
                # An older gh, whose JSON has no hosts in this shape.
                [ -z "${FAKE_GH_JSON_SHAPE:-}" ] || { echo '[]'; exit 0; }
                expires=""
                # A test changes the expiry mid-run through $FAKE_ORIGIN.expires.
                [ ! -e "${FAKE_ORIGIN}.expires" ] \\
                    || FAKE_GH_TOKEN_EXPIRES="$(cat "${FAKE_ORIGIN}.expires")"
                # As gh 2.108.0: a token from GH_TOKEN has no known expiry.
                [ -z "${GH_TOKEN:-}" ] || FAKE_GH_TOKEN_EXPIRES=""
                [ -z "${FAKE_GH_TOKEN_EXPIRES:-}" ] \\
                    || expires=', "tokenExpiresAt": "'"${FAKE_GH_TOKEN_EXPIRES}"'"'
                printf '{"hosts": {"github.com": [{"active": true, %s%s}]}}\\n' \\
                    '"login": "fixture", "token": "fixture-token"' "${expires}"
                exit 0 ;;
            *) exit 97 ;;
        esac
        [ -z "${FAKE_GH_AUTH_EXIT:-}" ] && exit 0
        echo "You are not logged into any GitHub hosts." >&2
        exit "${FAKE_GH_AUTH_EXIT}" ;;
    api)
        [ -z "${FAKE_GH_API_FAIL:-}" ] || { echo "gh: Bad Gateway (HTTP 502)" >&2; exit 1; }
        [ -z "${FAKE_GH_WARN:-}" ] || echo "gh: a warning on stderr" >&2
        shift
        path=""
        host=""
        include=""
        fields=()
        jq=""
        while [ $# -gt 0 ]; do
            case "$1" in
                --hostname) host="$2"; shift 2 ;;
                -i) include=1; shift ;;
                -f) fields+=("$2"); shift 2 ;;
                --jq) jq="$2"; shift 2 ;;
                -*) exit 97 ;;
                *) [ -z "${path}" ] || exit 97; path="$1"; shift ;;
            esac
        done
        [ "${host}" = github.com ] || exit 97
        field() {
            local each
            for each in "${fields[@]}"; do
                [ "${each%%=*}" = "$1" ] && { printf '%s' "${each#*=}"; return 0; }
            done
            exit 97
        }
        case "${path}" in
            "${repo}")
                if [ -n "${include}" ]; then
                    [ -z "${jq}" ] || exit 97
                    [ -z "${FAKE_GH_HEADERS_FAIL:-}" ] \\
                        || { echo "gh: Service Unavailable (HTTP 503)" >&2; exit 1; }
                    printf 'HTTP/2.0 200 OK\\r\\nContent-Type: application/json\\r\\n'
                    [ "${FAKE_GH_SCOPES-repo, workflow}" = none ] \\
                        || printf 'X-Oauth-Scopes: %s\\r\\n' "${FAKE_GH_SCOPES-repo, workflow}"
                    printf '\\r\\n{"full_name": "arubdesu/downtimer"}\\n'
                    exit 0
                fi
                [ "${jq}" = .permissions.push ] || exit 97
                echo "${FAKE_GH_PUSH:-true}" ;;
            "${repo}"/compare/main...*)
                [ "${jq}" = .status ] || exit 97
                slow compare
                commit="${path##*...}"
                origin cat-file -e "${commit}^{commit}" 2>/dev/null || not_found
                main="$(origin rev-parse refs/heads/main)"
                if [ "${main}" = "${commit}" ]; then echo identical
                elif origin merge-base --is-ancestor "${commit}" "${main}"; then echo behind
                elif origin merge-base --is-ancestor "${main}" "${commit}"; then echo ahead
                else echo diverged; fi ;;
            "${repo}"/git/ref/tags/*)
                [ "${jq}" = '.object.type + " " + .object.sha' ] || exit 97
                ref="refs/tags/${path##*/}"
                [ ! -e "${FAKE_ORIGIN}.reads-fail" ] \\
                    || { echo "gh: Service Unavailable (HTTP 503)" >&2; exit 1; }
                [ ! -e "${FAKE_ORIGIN}.404-once" ] || { rm "${FAKE_ORIGIN}.404-once"; not_found; }
                origin rev-parse --verify --quiet "${ref}" >/dev/null || not_found
                slow readback
                flaky="${FAKE_ORIGIN}.flaky"
                failed="$(cat "${flaky}" 2>/dev/null || echo 0)"
                if [ "${failed}" -lt "${FAKE_GH_FLAKY_READS:-0}" ]; then
                    echo $((failed + 1)) >"${flaky}"
                    [ -z "${FAKE_GH_FLAKY_404:-}" ] || not_found
                    echo "gh: Bad Gateway (HTTP 502)" >&2
                    exit 1
                fi
                echo "$(origin cat-file -t "${ref}") $(origin rev-parse "${ref}")" ;;
            "${repo}"/git/tags)
                [ "${jq}" = .sha ] && [ "$(field type)" = commit ] || exit 97
                slow tags
                [ -z "${FAKE_GH_TAG_OBJECT_FAIL:-}" ] || unprocessable
                origin cat-file -e "$(field object)^{commit}" 2>/dev/null || unprocessable
                printf 'object %s\\ntype commit\\ntag %s\\ntagger %s\\n\\n%s\\n' \\
                    "$(field object)" "$(field tag)" \\
                    "GitHub <noreply@github.com> 1766534400 +0000" "$(field message)" \\
                    | origin mktag ;;
            "${repo}"/git/tags/*)
                [ "${jq}" = .object.sha ] || exit 97
                [ -z "${FAKE_GH_TAGGED:-}" ] || { echo "${FAKE_GH_TAGGED}"; exit 0; }
                origin cat-file -p "${path##*/}" | sed -n 's/^object //p' ;;
            "${repo}"/git/refs)
                [ -z "${jq}" ] || exit 97
                [ -z "${FAKE_GH_REF_FAIL:-}" ] || unprocessable
                # The empty old value: made only if no such ref exists, as GitHub's 422 says.
                sha="$(field sha)"
                # A ref made lightweight, on the commit the tag object names, as a stand-in for
                # anything that replaced the tag between its ref's call and the read back.
                [ -z "${FAKE_GH_REF_LIGHTWEIGHT:-}" ] || sha="$(origin rev-parse "${sha}^{commit}")"
                origin update-ref "$(field ref)" "${sha}" "" 2>/dev/null || unprocessable
                echo '{"ref": "'"$(field ref)"'"}' ;;
            *) exit 97 ;;
        esac ;;
    release)
        case " $* " in *" --repo github.com/arubdesu/downtimer "*) ;; *) exit 97 ;; esac
        # The release's state, "true" for a draft and "false" once published, in
        # $FAKE_ORIGIN.release, and the names of its archives, one a line, in
        # $FAKE_ORIGIN.release.assets.
        state="${FAKE_ORIGIN}.release"
        attach() {
            local name
            : >"${state}.assets"
            for name; do
                case "${name}" in --*) break ;; esac
                echo "${name}" >>"${state}.assets"
            done
        }
        case "$2" in
            view)
                [ -e "${state}" ] || { echo "release not found" >&2; exit 1; }
                case " $* " in
                    *" --json isDraft --jq .isDraft "*) cat "${state}" ;;
                    *" --json isDraft,assets --jq .isDraft, .assets[].name "*)
                        cat "${state}"
                        [ ! -e "${state}.assets" ] || cat "${state}.assets" ;;
                    *" --json isDraft,assets "*)
                        echo '{"isDraft": '"$(cat "${state}")"', "assets": []}' ;;
                    *) exit 97 ;;
                esac
                exit 0 ;;
            upload)
                [ -e "${state}" ] || exit 97
                printf "cwd %s\n" "$(pwd -P)" >>"${FAKE_LOG}"
                case " $* " in *" --clobber "*) ;; *) exit 97 ;; esac
                attach "${@:4}"
                exit 0 ;;
            edit)
                [ -e "${state}" ] && [ "${*: -1}" = --draft=false ] || exit 97
                echo false >"${state}"
                exit 0 ;;
            create) ;;
            *) exit 97 ;;
        esac
        slow release
        printf "cwd %s\n" "$(pwd -P)" >>"${FAKE_LOG}"
        if [ "${FAKE_GH_RELEASE_EXIT:-0}" = 0 ]; then
            [ -n "${FAKE_GH_RELEASE_DRAFT:-}" ] && echo true >"${state}" || echo false >"${state}"
            # $FAKE_GH_RELEASE_DROPS_ASSET publishes it without its first archive.
            [ -n "${FAKE_GH_RELEASE_DROPS_ASSET:-}" ] && attach "${@:5}" || attach "${@:4}"
        fi
        # One read of the tag after the release answers 404, as a lagging replica can.
        [ -z "${FAKE_GH_404_AFTER_RELEASE:-}" ] || touch "${FAKE_ORIGIN}.404-once"
        # Every read after the release fails, as in an outage.
        [ -z "${FAKE_GH_READS_FAIL_AFTER_RELEASE:-}" ] || touch "${FAKE_ORIGIN}.reads-fail"
        # The tag moved to a lightweight one on another commit while the release was made.
        if [ -n "${FAKE_GH_RELEASE_MOVES_TAG:-}" ]; then
            tree="$(origin rev-parse "refs/heads/main^{tree}")"
            origin tag -f "$3" "$(origin commit-tree "${tree}" -m elsewhere)" >/dev/null
        fi
        exit "${FAKE_GH_RELEASE_EXIT:-0}" ;;
    *) exit 97 ;;
esac
""".replace("@GIT@", GIT),
}
# The fakes that are the real program unless a test sets one of these, so they are on PATH only
# for a run that sets one: a release runs these programs dozens of times, and a fake in front of
# one is a second process each time. `date` has no setting and is put there by `moves_clock`.
STAND_INS: Dict[str, Tuple[str, ...]] = {
    "date": (),
    "rm": ("FAKE_RM_FAIL", "FAKE_RM_SLOW"),
    "mv": ("FAKE_MV_FAIL",),
    "mktemp": ("FAKE_MKTEMP_FAIL",),
}
# Read by every bash a run starts, through BASH_ENV: `dirname` and `date` answered inside the shell,
# because a release starts them over forty times and each start is a process. `date` says when the
# run began, and is left out of a run whose test moves the clock. Anything unusual goes to the
# real program.
SHELL_DIRNAME = """dirname() {
    case "$#$1" in
        1/*/ | 1*//*) command dirname "$@" ;;
        1/*/*) printf '%s\\n' "${1%/*}" ;;
        *) command dirname "$@" ;;
    esac
}
"""
SHELL_DATE = """date() {{
    case "$*" in
        "-u +%s") echo {epoch} ;;
        "-u +%Y-%m-%dT%H:%M:%SZ") echo {now:%Y-%m-%dT%H:%M:%SZ} ;;
        "-u +%Y%m%d%H%M%S") echo {now:%Y%m%d%H%M%S} ;;
        *) command date "$@" ;;
    esac
}}
"""
# Fixture repositories are built and inspected with no global or system git config, so the
# developer's identity, signing, hooks and templates never reach them.
GIT_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
}
SEED_KEY = "nWGxne/9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A=\n"


def take_terminal() -> None:
    """In the child, after its new session: make its standard input the controlling terminal,
    and give SIGINT its default action. run-tests.sh runs the suite as a background job, which a
    non-interactive shell starts with SIGINT ignored, and bash can trap no signal it was started
    with ignored; the operator's shell starts the script with SIGINT at its default."""
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    signal.signal(signal.SIGINT, signal.SIG_DFL)


def write_executable(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def run_git(arguments: Sequence[str], cwd: str, home: str) -> str:
    finished = subprocess.run(
        [GIT, *arguments],
        cwd=cwd,
        env={**GIT_ENVIRONMENT, "HOME": home, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return finished.stdout.strip()


class ReleaseFixture(unittest.TestCase):
    """A checkout holding the real release.sh and release_feed.py, a fake build.sh and fakes.

    It is a git repository whose main is pushed to a bare origin beside it, which the fake gh
    answers for as GitHub, so GitHub's main contains the commit the run builds.
    """

    # Set by a test that moves the clock, so its runs ask the fake `date`.
    moves_clock = False
    template: str

    @classmethod
    def setUpClass(cls) -> None:
        """The checkout, its origin and the fakes, built once per class and copied by each test.

        Building them costs seven git launches, and macOS checks every newly written program the
        first time it runs, about 26ms each, so the tests link to one set of fakes instead of
        writing twenty."""
        super().setUpClass()
        cls.template = os.path.realpath(tempfile.mkdtemp(prefix="release-script-template."))
        cls.addClassCleanup(shutil.rmtree, cls.template)
        root = os.path.join(cls.template, "repo")
        for tool in ("release.sh", "release_feed.py", "source_fingerprint.py"):
            target = os.path.join(root, "tools", tool)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(os.path.join(REPO_ROOT, "tools", tool), target)
        write_executable(os.path.join(root, "build.sh"), FAKE_BUILD)
        # The munkipkg project the package's settings are read from, as the checkout has it, with
        # the fake build's version, so bumping the real APP_VERSION does not fail every test here.
        os.makedirs(os.path.join(root, "packaging"))
        with open(os.path.join(REPO_ROOT, "packaging", "build-info.plist"), "rb") as handle:
            build_info = plistlib.load(handle)
        build_info["version"] = "0.1.0"
        with open(os.path.join(root, "packaging", "build-info.plist"), "wb") as handle:
            plistlib.dump(build_info, handle)
        with open(os.path.join(root, "CHANGELOG.md"), "w") as handle:
            handle.write(CHANGELOG)
        # What the fake build writes, ignored as the real checkout ignores build/; a file as well,
        # since one test puts a file where the folder goes.
        with open(os.path.join(root, ".gitignore"), "w") as handle:
            handle.write("build\nbuild-env.txt\n")
        origin = os.path.join(cls.template, "origin.git")
        for arguments in (
            ("init", "--quiet", "--template=", "--initial-branch=main"),
            ("add", "--all"),
            ("commit", "--quiet", "-m", "the fixture"),
            ("init", "--quiet", "--template=", "--bare", origin),
            ("remote", "add", "origin", origin),
            ("push", "--quiet", "origin", "main"),
        ):
            run_git(arguments, root, cls.template)
        # The empty --template leaves this out with git's sample hooks; tests write its exclude.
        os.mkdir(os.path.join(root, ".git", "info"))
        for name, body in FAKES.items():
            # Every fake but gh records a GH_TOKEN it was handed, which only gh may see.
            leak = "" if name == "gh" else LEAK_CHECK
            # These run often and decide nothing a test reads from the log.
            quiet = name in STAND_INS or name == "sleep"
            header = "#!/bin/bash\n" if quiet else FAKE_HEADER
            folder = os.path.join("stand-ins", name) if name in STAND_INS else "fakes"
            path = os.path.join(cls.template, folder, name)
            write_executable(path, header + leak + body)
            # Shared by the class's tests, which may remove their link and never write through it.
            os.chmod(path, 0o555)

    def setUp(self) -> None:
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="release-script-test."))
        self.addCleanup(shutil.rmtree, self.directory)
        self.root = os.path.join(self.directory, "repo")
        self.origin = os.path.join(self.directory, "origin.git")
        shutil.copytree(os.path.join(self.template, "repo"), self.root)
        shutil.copytree(os.path.join(self.template, "origin.git"), self.origin)
        config = os.path.join(self.root, ".git", "config")
        with open(config) as handle:
            settings = handle.read()
        with open(config, "w") as handle:
            handle.write(settings.replace(self.template, self.directory))
        self.fakes = os.path.join(self.directory, "fakes")
        shutil.copytree(os.path.join(self.template, "fakes"), self.fakes, copy_function=os.link)
        self.log = os.path.join(self.directory, "calls.log")
        self.key = os.path.join(self.directory, "key")
        with open(self.key, "w") as handle:
            handle.write(SEED_KEY)

    def git(self, *arguments: str, cwd: Optional[str] = None) -> str:
        return run_git(arguments, cwd or self.root, self.directory)

    def tags(self, repository: Optional[str] = None) -> List[str]:
        """The tags in the checkout, or in the repository named, such as the bare origin."""
        return self.git("-C", repository or self.root, "tag", "--list").split()

    def commit_and_push_new(self, path: str) -> None:
        self.git("add", path)
        self.git("commit", "--quiet", "-m", "add " + path)
        self.git("push", "--quiet", "origin", "main")

    def commit_and_push(self, message: str) -> None:
        self.git("commit", "--quiet", "--all", "-m", message)
        self.git("push", "--quiet", "origin", "main")

    def environment(self, settings: Dict[str, str]) -> Dict[str, str]:
        # The folders of the stand-ins this run needs, ahead of the fakes.
        stand_ins = [
            os.path.join(self.template, "stand-ins", name)
            for name, names in STAND_INS.items()
            if any(settings.get(each) for each in names) or (name == "date" and self.moves_clock)
        ]
        now = datetime.datetime.now(datetime.timezone.utc)
        shell = os.path.join(self.directory, "shell.sh")
        with open(shell, "w") as handle:
            handle.write(SHELL_DIRNAME)
            if not self.moves_clock:
                handle.write(SHELL_DATE.format(now=now, epoch=int(now.timestamp())))
        environment = {
            "BASH_ENV": shell,
            "PATH": ":".join(stand_ins + [self.fakes, "/usr/bin", "/bin"]),
            "HOME": self.directory,
            "FAKE_LOG": self.log,
            "PYTHON": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1",
            "RELEASE_DOMAIN": DOMAIN,
            "RELEASE_BUCKET": BUCKET,
            "WRANGLER": os.path.join(self.fakes, "wrangler"),
            "BUILD_VERSION": BUILD,
            "GIT_CEILING_DIRECTORIES": self.directory,
            "FAKE_ORIGIN": self.origin,
            # gh's stderr file goes in the fixture, not the system's temporary folder.
            "TMPDIR": self.directory,
            **GIT_ENVIRONMENT,
        }
        environment.update(settings)
        # Every name whose value is UNSET, removed.
        return {name: value for name, value in environment.items() if value != UNSET}

    def run_release(
        self,
        *arguments: str,
        cwd: Optional[str] = None,
        stdin: str = "",
        **settings: str,
    ) -> Tuple[int, str]:
        finished = subprocess.run(
            [BASH, os.path.join(self.root, "tools", "release.sh"), *arguments],
            cwd=cwd or self.root,
            env=self.environment(settings),
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        return finished.returncode, finished.stdout + finished.stderr

    def release_at_prompt(
        self, stdin: str, prompt: str, act: Callable[[int], None], **settings: str
    ) -> Tuple[int, str]:
        """Run a release on a pseudo-terminal, as the operator does, typing `stdin`, and once it
        has printed `prompt`, call `act` with the terminal's controlling side.

        The script is a new session's leader with the terminal as its controlling terminal, so it
        and every child it starts are the terminal's foreground process group, and a Ctrl-C typed
        there (0x03) reaches all of them at once, as it does for the operator. The script prints
        each prompt inside `confirm`, after the INT trap is set."""
        controller, terminal = pty.openpty()
        try:
            process = subprocess.Popen(
                [BASH, os.path.join(self.root, "tools", "release.sh")],
                cwd=self.root,
                env=self.environment(settings),
                stdin=terminal,
                stdout=terminal,
                stderr=terminal,
                start_new_session=True,
                preexec_fn=take_terminal,
            )
        finally:
            os.close(terminal)
        self.addCleanup(os.close, controller)
        printed = bytearray()

        def read_some() -> bool:
            """Whatever the terminal has within a second; False once no one has it open."""
            ready, _, _ = select.select([controller], [], [], 1)
            if not ready:
                return True
            try:
                chunk = os.read(controller, 65536)
            except OSError:
                return False
            printed.extend(chunk)
            return bool(chunk)

        os.write(controller, stdin.encode())
        deadline = time.monotonic() + 120
        while prompt.encode() not in printed and time.monotonic() < deadline:
            if not read_some():
                break
        self.assertIn(prompt.encode(), bytes(printed), printed.decode(errors="replace"))
        act(controller)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and read_some():
            pass
        try:
            process.wait(timeout=60)
        finally:
            process.kill()
        return process.returncode, printed.decode(errors="replace").replace("\r\n", "\n")

    def interrupt_release(self, stdin: str, prompt: str, **settings: str) -> Tuple[int, str]:
        """Ctrl-C, typed once the run is waiting at `prompt`."""

        def control_c(terminal: int) -> None:
            os.write(terminal, b"\x03")

        return self.release_at_prompt(stdin, prompt, control_c, **settings)

    def interrupt_after_return(self, stdin: str, prompt: str, slow: str) -> Tuple[int, str]:
        """Return at `prompt`, then Ctrl-C once the fake gh's `slow` call, armed only now, waits:
        the gap between a step's Return and its operation."""

        def return_then_control_c(terminal: int) -> None:
            with open(self.origin + ".armed", "w"):
                pass
            os.write(terminal, b"\n")
            deadline = time.monotonic() + 30
            while not os.path.exists(self.origin + ".waiting") and time.monotonic() < deadline:
                time.sleep(0.05)
            os.write(terminal, b"\x03")

        return self.release_at_prompt(
            stdin,
            prompt,
            return_then_control_c,
            FAKE_GH_SLOW=slow,
            FAKE_GH_SLOW_ARMED="1",
            **self.signed_settings(),
        )

    def return_after(self, stdin: str, prompt: str, change: Callable[[], None]) -> Tuple[int, str]:
        """Make `change` while the run waits at `prompt`, then type Return there, then Ctrl-D."""

        def answer(terminal: int) -> None:
            change()
            os.write(terminal, b"\n\x04")

        return self.release_at_prompt(stdin, prompt, answer, **self.signed_settings())

    def github_checks(self, tag: str = TAG) -> List[str]:
        """The gh calls a release makes before it builds, in order."""
        repo = "repos/" + GITHUB_REPO
        return [
            "gh auth status --active --no-refresh --hostname github.com --json hosts --show-token",
            "gh auth status --active --no-refresh --hostname github.com",
            "gh api --hostname github.com -i " + repo,
            "gh api --hostname github.com {} --jq .permissions.push".format(repo),
        ] + self.rechecks(tag)

    def rechecks(self, tag: str = TAG) -> List[str]:
        """The checks asked again after the Return of the first upload, the feed and the tag: main,
        the tag."""
        repo = "repos/" + GITHUB_REPO
        return [
            "gh api --hostname github.com {}/compare/main...{} --jq .status".format(
                repo, self.git("rev-parse", "HEAD")
            ),
            'gh api --hostname github.com {}/git/ref/tags/{} --jq .object.type + " " + '
            ".object.sha".format(repo, tag),
        ]

    def tag_creation(self, tag: str = TAG) -> List[str]:
        """The gh calls after the tag's Return: the two checks again, the tag object, its ref."""
        repo = "repos/" + GITHUB_REPO
        commit = self.git("rev-parse", "HEAD")
        tag_object = self.git("-C", self.origin, "rev-parse", "refs/tags/" + tag)
        return self.rechecks(tag) + [
            "gh api --hostname github.com {}/git/tags -f tag={} "
            "-f message=Downtimer 0.1.0 ({}) "
            "-f object={} -f type=commit --jq .sha".format(repo, tag, BUILD, commit),
            "gh api --hostname github.com {}/git/refs -f ref=refs/tags/{} -f sha={}".format(
                repo, tag, tag_object
            ),
        ]

    def tag_checks(self, tag: str = TAG) -> List[str]:
        """The gh calls that read what the tag names on GitHub."""
        repo = "repos/" + GITHUB_REPO
        tag_object = self.git("-C", self.origin, "rev-parse", "refs/tags/" + tag)
        return [
            'gh api --hostname github.com {}/git/ref/tags/{} --jq .object.type + " " + '
            ".object.sha".format(repo, tag),
            "gh api --hostname github.com {}/git/tags/{} --jq .object.sha".format(repo, tag_object),
        ]

    def tag_on_github(self, commit: str = "HEAD") -> None:
        """An annotated tag of the release's name on GitHub, naming `commit`."""
        self.git("-C", self.origin, "tag", "-a", TAG, self.git("rev-parse", commit), "-m", "made")

    def paste_into_zsh(self, lines: List[str]) -> str:
        """Paste lines into an interactive zsh with no startup files, as the operator does. Its
        interactivecomments is off, so a `#` line is a command, and an apostrophe in one opens a
        quote that swallows every line after it. gh needs no GH_HOST: each command names its host;
        the fake gh asks for the settings the script would have given it."""
        environment = self.environment(
            {"GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1", "GH_TOKEN": "fixture-token"}
        )
        finished = subprocess.run(
            [ZSH, "-f", "-i"],
            cwd=self.root,
            env=environment,
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return finished.stdout + finished.stderr

    def recovery_lines(self) -> List[str]:
        with open(self.recovery_file()) as handle:
            return handle.read().splitlines()

    def recovery_file(self) -> str:
        return self.release_path("recovery.txt")

    def clear_recovery(self) -> None:
        """What the operator does once a stopped release is finished: remove its recovery file."""
        if os.path.exists(self.recovery_file()):
            os.remove(self.recovery_file())

    def signed_settings(self) -> Dict[str, str]:
        return {
            "SIGNING_IDENTITY": "Developer ID Application: Fixture (TEAMFIXTURE)",
            "NOTARY_PROFILE": "fixture-profile",
            "UPDATE_KEY_FILE": self.key,
        }

    def calls(self, name: Optional[str] = None) -> List[str]:
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            lines = handle.read().splitlines()
        return [line for line in lines if name is None or line.split(" ", 1)[0] == name]

    def built_with(self) -> Dict[str, str]:
        with open(os.path.join(self.root, "build-env.txt")) as handle:
            # One NAME=value per line, split on the first "=".
            return dict(line.split("=", 1) for line in handle.read().splitlines())

    def release_path(self, name: str) -> str:
        return os.path.join(self.root, "build", "release", name)

    def pointer(self) -> Dict[str, object]:
        with open(self.release_path("latest.json")) as handle:
            loaded = json.load(handle)
        self.assertIsInstance(loaded, dict)
        return dict(loaded)


class Arguments(ReleaseFixture):
    def test_help_prints_the_usage_and_runs_nothing(self) -> None:
        status, output = self.run_release("--help")
        self.assertEqual(status, 0, output)
        self.assertIn("usage: tools/release.sh [--dry-run | --local] [--no-dmg] [--help]", output)
        self.assertEqual(self.calls(), [])

    def test_an_unknown_argument_is_a_usage_error_and_runs_nothing(self) -> None:
        status, output = self.run_release("--dry-rnu")
        self.assertEqual(status, 64, output)
        self.assertIn("usage:", output)
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))


class Refusals(ReleaseFixture):
    def test_outside_the_checkout_it_refuses_before_anything_runs(self) -> None:
        status, output = self.run_release("--dry-run", cwd=self.directory)
        self.assertEqual(status, 1, output)
        self.assertEqual(self.calls(), [])

    def test_a_wrangler_config_in_or_above_the_working_directory_is_refused(self) -> None:
        for name, where in (
            ("wrangler.toml", self.root),
            ("wrangler.json", self.directory),
            ("wrangler.jsonc", os.path.join(self.root, "tools")),
        ):
            with self.subTest(name=name):
                config = os.path.join(where, name)
                with open(config, "w") as handle:
                    handle.write("{}\n")
                status, output = self.run_release("--dry-run", cwd=os.path.join(self.root, "tools"))
                os.remove(config)
                self.assertEqual(status, 2, output)
                self.assertIn(config, output)
                self.assertEqual(self.calls("git"), [])

    def test_a_dirty_tree_is_refused_unless_allowed(self) -> None:
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# an uncommitted change\n")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 3, output)
        self.assertIn("M build.sh", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        status, output = self.run_release("--dry-run", ALLOW_DIRTY="1")
        self.assertEqual(status, 0, output)

    def test_a_release_refuses_paths_git_status_does_not_see(self) -> None:
        # Marked assume-unchanged or skip-worktree, a file can differ from the commit while git
        # status prints nothing; a release refuses either mark, and a dry run builds anyway.
        for mark in ("--assume-unchanged", "--skip-worktree"):
            with self.subTest(mark=mark):
                self.git("update-index", mark, "build.sh")
                status, output = self.run_release(**self.signed_settings())
                self.git("update-index", "--no" + mark[1:], "build.sh")
                self.assertEqual(status, 3, output)
                self.assertIn("assume-unchanged or skip-worktree", output)
                self.assertIn("build.sh", output)
                self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        self.git("update-index", "--assume-unchanged", "build.sh")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)

    def test_a_release_refuses_files_the_build_reads_that_the_commit_lacks(self) -> None:
        # Hidden from git status by .git/info/exclude, or by status.showUntrackedFiles=no.
        os.makedirs(os.path.join(self.root, "daemon"))
        with open(os.path.join(self.root, "daemon", "extra.py"), "w") as handle:
            handle.write("x = 1\n")
        with open(os.path.join(self.root, ".git", "info", "exclude"), "a") as handle:
            handle.write("daemon/*.py\n")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 3, output)
        self.assertIn("daemon/extra.py", output)
        self.assertIn("which the commit does not have", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        os.remove(os.path.join(self.root, "daemon", "extra.py"))
        self.git("config", "status.showUntrackedFiles", "no")
        with open(os.path.join(self.root, "notes.txt"), "w") as handle:
            handle.write("untracked\n")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 3, output)
        self.assertIn("?? notes.txt", output)
        os.remove(os.path.join(self.root, "notes.txt"))
        # Made during the build: an excluded file the build read, or a mark git status hides.
        for name in ("FAKE_HIDDEN_DURING_BUILD", "FAKE_ASSUME_DURING_BUILD"):
            with self.subTest(name=name):
                status, output = self.run_release(
                    stdin=EVERY_RETURN, **{name: "1"}, **self.signed_settings()
                )
                self.assertEqual(status, 15, output)
                self.assertEqual(self.calls("wrangler"), [])
                self.git("update-index", "--no-assume-unchanged", "build.sh")
                if os.path.exists(os.path.join(self.root, "daemon", "late.py")):
                    os.remove(os.path.join(self.root, "daemon", "late.py"))

    def test_a_symlink_the_build_would_copy_is_refused(self) -> None:
        os.makedirs(os.path.join(self.root, "daemon"))
        with open(os.path.join(self.root, "outside.txt"), "w") as handle:
            handle.write("x = 1\n")
        os.symlink("../outside.txt", os.path.join(self.root, "daemon", "linked.py"))
        self.git("add", "outside.txt", "daemon/linked.py")
        self.commit_and_push("a symlink the build copies")
        self.assertEqual(self.git("status", "--porcelain"), "", "git status sees nothing")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 3, output)
        self.assertIn("(a symlink) daemon/linked.py", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_a_symlinked_folder_the_build_would_copy_is_refused(self) -> None:
        outside = os.path.join(self.directory, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "Linked.swift"), "w") as handle:
            handle.write("// reached through the link\n")
        os.makedirs(os.path.join(self.root, "app", "Sources"))
        os.symlink(outside, os.path.join(self.root, "app", "Sources", "Linked"))
        self.git("add", "app/Sources/Linked")
        self.commit_and_push("a linked folder the build copies")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 3, output)
        self.assertIn("(a symlink) app/Sources/Linked", output)

    def test_a_cleanup_that_cannot_remove_gh_errors_keeps_the_exit_and_frees_the_lock(
        self,
    ) -> None:
        status, output = self.run_release(
            stdin="no\n", FAKE_RM_FAIL="downtimer-release-gh", **self.signed_settings()
        )
        self.assertEqual(status, 43, output)
        self.assertIn("rm: Operation not permitted", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build", "release.lock")))

    def test_a_core_worktree_elsewhere_never_hides_a_changed_tree(self) -> None:
        # The repository's config points git status at a clean copy of the tree; build.sh copies
        # from the checkout, which has a change.
        elsewhere = os.path.join(self.directory, "elsewhere")
        shutil.copytree(self.root, elsewhere, ignore=shutil.ignore_patterns(".git"))
        self.git("config", "core.worktree", elsewhere)
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# not in the commit\n")
        self.assertEqual(self.git("status", "--porcelain"), "", "git status reads elsewhere")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 3, output)
        self.assertIn("build.sh", output)

    def test_a_replaced_commit_never_makes_a_changed_tree_look_clean(self) -> None:
        # git replace points HEAD's commit at one whose tree matches the changed checkout, so a
        # git that read replacements would call the checkout clean.
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# not in the commit\n")
        self.git("add", "build.sh")
        tree = self.git("write-tree")
        other = self.git("commit-tree", tree, "-p", "HEAD", "-m", "the changed tree")
        self.git("replace", self.git("rev-parse", "HEAD"), other)
        self.assertEqual(self.git("status", "--porcelain"), "", "git status reads the replacement")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 3, output)
        self.assertIn("build.sh", output)

    def test_a_tree_whose_state_cannot_be_read_is_refused(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_GIT_FAIL="1")
        self.assertEqual(status, 3, output)
        self.assertIn("could not read the tree's state", output)


class BuildRefusals(ReleaseFixture):
    """Settings, the release's name, and the bundle held to them."""

    def test_a_signed_release_needs_every_setting_and_a_wrangler_before_it_builds(self) -> None:
        for missing in ("SIGNING_IDENTITY", "NOTARY_PROFILE", "UPDATE_KEY_FILE"):
            with self.subTest(missing=missing):
                settings = self.signed_settings()
                del settings[missing]
                status, output = self.run_release(**settings)
                self.assertEqual(status, 4, output)
                self.assertIn(missing, output)
        status, output = self.run_release(
            **self.signed_settings(), WRANGLER=os.path.join(self.directory, "no-wrangler")
        )
        self.assertEqual(status, 5, output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_an_unset_wrangler_is_the_workers_pinned_copy(self) -> None:
        # Unset, WRANGLER is the copy npm ci installs in workers/latest-redirect, never a path
        # outside the checkout: missing, a release stops at 5 and says how to install it.
        worker = os.path.join(self.root, "workers", "latest-redirect")
        pinned = os.path.join(worker, "node_modules", ".bin", "wrangler")
        status, output = self.run_release(**self.signed_settings(), WRANGLER=UNSET)
        self.assertEqual(status, 5, output)
        self.assertIn("no wrangler at " + pinned, output)
        self.assertIn("npm ci in workers/latest-redirect", output)
        # Installed, and ignored as the real checkout ignores node_modules/, it passes the check,
        # and the run goes on to the build, which fails here on purpose.
        write_executable(pinned, "#!/bin/bash\nexit 0\n")
        with open(os.path.join(self.root, ".git", "info", "exclude"), "a") as handle:
            handle.write("node_modules/\n")
        status, output = self.run_release(
            **self.signed_settings(), WRANGLER=UNSET, FAKE_BUILD_EXIT="12"
        )
        self.assertEqual(status, 14, output)
        self.assertIn("build.sh exited 12", output)

    def test_the_wrangler_pin_is_compared_with_npms_latest_and_never_stops_a_run(self) -> None:
        # A note, never a stop: a newer wrangler names the command that updates the pin, the same
        # version says so, and npm unanswered is said and skipped. --local publishes nothing and
        # asks nothing.
        worker = os.path.join(self.root, "workers", "latest-redirect")
        os.makedirs(worker)
        with open(os.path.join(worker, "package.json"), "w") as handle:
            handle.write('{\n  "devDependencies": {\n    "wrangler": "4.176.0"\n  }\n}\n')
        self.commit_and_push_new("workers/latest-redirect/package.json")
        status, output = self.run_release("--dry-run", FAKE_NPM_LATEST="4.177.0")
        self.assertEqual(status, 0, output)
        self.assertIn("wrangler 4.176.0 is pinned and npm's latest is 4.177.0", output)
        self.assertIn("npm install --save-dev --save-exact wrangler@4.177.0", output)
        status, output = self.run_release("--dry-run", FAKE_NPM_LATEST="4.176.0")
        self.assertEqual(status, 0, output)
        self.assertIn("wrangler 4.176.0 is pinned, npm's latest", output)
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertIn("could not ask npm for wrangler's latest version; the pin is 4.176.0", output)
        asked = len(self.calls("npm"))
        self.assertEqual(asked, 3)
        status, output = self.run_release("--local", **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(len(self.calls("npm")), asked)

    def test_the_workers_lockfile_names_no_registry(self) -> None:
        # The repository is public and npm writes the registry it used into each "resolved" URL, so
        # a lockfile made behind a private npm proxy would publish that host and fail npm ci
        # everywhere else. The Worker's .npmrc tells npm to leave those URLs out.
        worker = os.path.join(REPO_ROOT, "workers", "latest-redirect")
        with open(os.path.join(worker, ".npmrc"), encoding="utf-8") as handle:
            self.assertIn("omit-lockfile-registry-resolved=true", handle.read().split())
        with open(os.path.join(worker, "package-lock.json"), encoding="utf-8") as handle:
            lockfile = json.load(handle)
        packages = lockfile["packages"]
        # The pin in package.json, whatever version a change raises it to, is the one installed.
        with open(os.path.join(worker, "package.json"), encoding="utf-8") as handle:
            pin = json.load(handle)["devDependencies"]["wrangler"]
        self.assertRegex(pin, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(packages[""]["devDependencies"]["wrangler"], pin)
        self.assertEqual(packages["node_modules/wrangler"]["version"], pin)
        # Every package but the Worker's own entry ("") has its checksum and no URL.
        dependencies = {name: entry for name, entry in packages.items() if name}
        self.assertTrue(dependencies)
        for name, entry in dependencies.items():
            self.assertNotIn("resolved", entry, name)
            self.assertIn("integrity", entry, name)

    def test_a_public_key_that_is_not_the_key_files_is_refused(self) -> None:
        status, output = self.run_release(
            "--dry-run", UPDATE_KEY_FILE=self.key, UPDATE_PUBLIC_KEY="bm90IHRoaXMga2V5"
        )
        self.assertEqual(status, 13, output)

    def test_a_failed_build_stops_the_release(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_BUILD_EXIT="12")
        self.assertEqual(status, 14, output)
        self.assertIn("build.sh exited 12", output)

    def test_a_bundle_that_does_not_seal_the_feed_is_refused(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_SEALED_FEED="")
        self.assertEqual(status, 15, output)
        self.assertIn("DowntimerUpdateFeedURL", output)

    def test_a_version_or_build_that_cannot_name_a_folder_or_tag_is_refused_before_the_build(
        self,
    ) -> None:
        # A '/' would nest the object key's folder, a quote or backslash would break the
        # pointer, '..' is no tag name, and anything but YYYYMMDD.HHMM could sort wrong in the
        # updater, which orders builds by their period-separated integers.
        for build in (
            "2026/1224",
            '2026"1224',
            "2026\\1224",
            "2026..1224",
            "20261224",
            "1.2",
            "20261224.07001",
            "20261224.0700-mod",
            "2026122a.0700",
        ):
            with self.subTest(build=build):
                status, output = self.run_release("--dry-run", BUILD_VERSION=build)
                self.assertEqual(status, 6, output)
                self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        build_sh = os.path.join(self.root, "build.sh")
        with open(build_sh) as handle:
            script = handle.read()
        for line in ('APP_VERSION="0.1/0"', 'APP_VERSION="0.1.0"\nAPP_VERSION="0.2.0"', ""):
            with self.subTest(line=line):
                with open(build_sh, "w") as handle:
                    handle.write(script.replace('APP_VERSION="0.1.0"', line, 1))
                status, output = self.run_release("--dry-run", ALLOW_DIRTY="1")
                self.assertEqual(status, 6, output)
                self.assertIn("APP_VERSION", output)
                self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_a_bundle_that_is_not_the_version_build_and_commit_named_is_refused(self) -> None:
        commit = self.git("rev-parse", "--short=8", "HEAD")
        for name, value in (
            ("FAKE_SHORT_VERSION", "0.1.1 ({})".format(commit)),
            ("FAKE_SHORT_VERSION", "0.1.0 (0badc0de)"),
            ("FAKE_SHORT_VERSION", "0.1.0"),
            # A shorter id, or one without its closing parenthesis, is not the stamp.
            ("FAKE_SHORT_VERSION", "0.1.0 ({})".format(commit[:1])),
            ("FAKE_SHORT_VERSION", "0.1.0 ({}".format(commit)),
            ("FAKE_BUNDLE_BUILD", "20261224.0701"),
        ):
            with self.subTest(name=name, value=value):
                status, output = self.run_release("--dry-run", **{name: value})
                self.assertEqual(status, 15, output)
                self.assertFalse(os.path.exists(self.release_path("latest.json")))
        # build.sh's -mod, for a dirty tree, still names the commit, which a dry run and --local
        # accept. A release refuses it: the tree changed after it was checked, and its tag would
        # name a commit that does not contain the build.
        modified = "0.1.0 ({}-mod)".format(commit)
        status, output = self.run_release("--dry-run", FAKE_SHORT_VERSION=modified)
        self.assertEqual(status, 0, output)
        status, output = self.run_release(
            "--local", FAKE_SHORT_VERSION=modified, **self.signed_settings()
        )
        self.assertEqual(status, 0, output)
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_SHORT_VERSION=modified, **self.signed_settings()
        )
        self.assertEqual(status, 15, output)
        self.assertIn("built from uncommitted changes", output)
        self.assertEqual(self.calls("wrangler"), [])
        self.assertEqual(self.tags(self.origin), [])

    def test_a_tree_or_head_that_changes_during_the_build_is_refused_before_any_upload(
        self,
    ) -> None:
        for name in ("FAKE_DIRTY_DURING_BUILD", "FAKE_COMMIT_DURING_BUILD"):
            with self.subTest(name=name):
                status, output = self.run_release(
                    stdin=EVERY_RETURN, **{name: "1"}, **self.signed_settings()
                )
                self.assertEqual(status, 15, output)
                self.assertEqual(self.calls("wrangler"), [])
                self.assertEqual(self.tags(self.origin), [])
                self.git("reset", "--quiet", "--hard", "origin/main")


class GitHubRefusals(ReleaseFixture):
    """What GitHub and the update host must say before anything is built."""

    def test_a_gh_answering_in_another_shape_is_named_with_its_version(self) -> None:
        status, output = self.run_release(FAKE_GH_JSON_SHAPE="1", **self.signed_settings())
        self.assertEqual(status, 7, output)
        self.assertIn("gh answered in a shape not expected", output)
        self.assertIn("2.108.0 known good, and this one is gh version 2.108.0 (fixture)", output)
        self.assertNotIn("gh auth login", output)

    def test_a_dry_run_reports_every_github_check_after_a_refusal(self) -> None:
        self.tag_on_github("HEAD")
        status, output = self.run_release("--dry-run", FAKE_GH_SCOPES="gist", FAKE_GH_PUSH="false")
        self.assertEqual(status, 0, output)
        for code, said in (
            (7, "neither the repo nor the public_repo scope"),
            (7, "cannot push to " + GITHUB_REPO),
            (9, "is on GitHub already and names this commit"),
        ):
            self.assertIn("a release would stop here with exit {}: ".format(code), output)
            self.assertIn(said, output)

    def test_gh_missing_logged_out_unable_to_push_or_failing_is_refused_before_the_build(
        self,
    ) -> None:
        status, output = self.run_release(FAKE_GH_AUTH_EXIT="1", **self.signed_settings())
        self.assertEqual(status, 7, output)
        self.assertIn("gh has no token for github.com it can hand over without a refresh", output)
        self.assertIn("(no active account with a token)", output)
        self.assertEqual(self.calls("gh"), self.github_checks()[:1])
        for name, value, said in (
            ("FAKE_GH_PUSH", "false", "cannot push to " + GITHUB_REPO),
            ("FAKE_GH_API_FAIL", "1", "(HTTP 502)"),
        ):
            with self.subTest(name=name):
                status, output = self.run_release(**{name: value}, **self.signed_settings())
                self.assertEqual(status, 7, output)
                self.assertIn(said, output)
        os.remove(os.path.join(self.fakes, "gh"))
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 7, output)
        self.assertIn("no gh on PATH", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_a_commit_githubs_main_does_not_contain_is_refused_before_the_build(self) -> None:
        # Committed and never pushed: GitHub has no such commit, whatever this checkout's
        # origin/main says.
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# committed and never pushed\n")
        self.git("commit", "--quiet", "--all", "-m", "not pushed")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 8, output)
        self.assertIn("GitHub has no commit", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        # Pushed to another branch, so GitHub has it and main does not contain it, while this
        # checkout's stale origin/main is moved to it by hand: GitHub decides, not the local ref.
        self.git("push", "--quiet", "origin", "HEAD:refs/heads/side")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 8, output)
        self.assertIn("with main as 'ahead': main does not contain it", output)
        # Never a fetch, which could prompt for git credentials.
        self.assertEqual([line for line in self.calls("git") if " fetch" in line], [])
        # Once main has it, the same commit passes.
        self.git("push", "--quiet", "origin", "HEAD:refs/heads/main")
        status, output = self.run_release("--no-dmg", stdin="\n" * 7, **self.signed_settings())
        self.assertEqual(status, 0, output)

    def test_a_tag_of_this_releases_name_on_github_is_refused_before_the_build(self) -> None:
        # On this commit, as a run that stopped after its tag leaves it: refused before anything
        # is built or uploaded, with the command that makes the release from build/release.
        self.tag_on_github()
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 9, output)
        self.assertIn("the tag {} is on GitHub already and names this commit".format(TAG), output)
        # The tag says nothing about its uploads: what to check is live, never a bare release
        # command.
        self.assertNotIn("gh release create", output)
        for object_key in (ZIP_OBJECT, DMG_OBJECT, "Downtimer.dmg", "releases/latest.json"):
            self.assertIn("curl -q -sI https://{}/{};".format(DOMAIN, object_key), output)
        self.assertIn("the feed must list build " + BUILD, output)
        # With a recovery file, from the run that stopped, it names that instead.
        os.makedirs(self.release_path(""), exist_ok=True)
        with open(self.recovery_file(), "w") as handle:
            handle.write("echo recovery\n")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 9, output)
        self.assertIn(self.recovery_file() + " has the commands that finish it", output)
        self.assertNotIn("curl -q -sI", output)
        self.clear_recovery()
        self.assertEqual(self.calls("wrangler"), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        # On another commit, annotated or not: this build number is taken.
        self.git("-C", self.origin, "tag", "-d", TAG)
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# a later commit\n")
        self.commit_and_push("a later commit")
        for annotated in (True, False):
            with self.subTest(annotated=annotated):
                if annotated:
                    self.tag_on_github("HEAD~1")
                else:
                    self.git("-C", self.origin, "tag", TAG, self.git("rev-parse", "HEAD~1"))
                status, output = self.run_release(**self.signed_settings())
                self.git("-C", self.origin, "tag", "-d", TAG)
                self.assertEqual(status, 9, output)
                tagged = self.git("rev-parse", "HEAD~1")
                self.assertIn("naming {}, not an annotated tag".format(tagged), output)
                self.assertIn("pick another BUILD_VERSION", output)
                self.assertNotIn("gh release create", output)
        # Lightweight, on this very commit: not a tag this script makes, so no release is offered.
        self.git("-C", self.origin, "tag", TAG, self.git("rev-parse", "HEAD"))
        status, output = self.run_release(**self.signed_settings())
        self.git("-C", self.origin, "tag", "-d", TAG)
        self.assertEqual(status, 9, output)
        self.assertIn(
            "a commit naming {}, not an annotated tag".format(self.git("rev-parse", "HEAD")), output
        )
        self.assertNotIn("gh release create", output)
        # No local tag is read: one in this checkout alone stops nothing.
        self.git("tag", TAG)
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertNotIn("exit 9:", output)

    def test_a_live_feed_item_of_this_build_number_is_refused_before_the_build(self) -> None:
        feed = os.path.join(self.directory, "live.xml")
        for build, refused in (("20261224.0700", True), ("20261220.0100", False)):
            with self.subTest(build=build):
                with open(feed, "w") as handle:
                    handle.write(
                        release_feed.render_feed(
                            [{"version": build, "shortVersionString": "0.0.9 (abcdef12)"}]
                        )
                    )
                status, output = self.run_release(
                    FAKE_LIVE_STATUS="200", FAKE_LIVE_FEED=feed, **self.signed_settings()
                )
                if refused:
                    self.assertEqual(status, 10, output)
                    self.assertIn(
                        "has an item of build {} already, version 0.0.9 (abcdef12)".format(build),
                        output,
                    )
                    self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
                else:
                    self.assertNotIn("exit 10", output)
                    self.assertNotIn("FATAL (exit 10)", output)
        for status_code in ("403", "502"):
            with self.subTest(status=status_code):
                status, output = self.run_release(
                    FAKE_LIVE_STATUS=status_code, **self.signed_settings()
                )
                self.assertEqual(status, 10, output)
                self.assertIn("answered {} when asked for its items".format(status_code), output)

    def test_no_temporary_file_for_the_live_feed_refuses_and_a_dry_run_goes_on(self) -> None:
        status, output = self.run_release(
            FAKE_MKTEMP_FAIL="downtimer-release-feed", **self.signed_settings()
        )
        self.assertEqual(status, 10, output)
        self.assertIn("FATAL (exit 10): could not make a temporary file to check", output)
        self.assertIn("Permission denied", output)
        self.assertFalse(any("index.xml" in line for line in self.calls("curl")), output)
        status, output = self.run_release("--dry-run", FAKE_MKTEMP_FAIL="downtimer-release-feed")
        self.assertEqual(status, 0, output)
        self.assertIn("a release would stop here with exit 10: could not make a temporary", output)
        self.assertIn("dry run finished", output)

    def test_no_temporary_file_for_ghs_errors_says_so(self) -> None:
        status, output = self.run_release(
            FAKE_MKTEMP_FAIL="downtimer-release-gh", **self.signed_settings()
        )
        self.assertEqual(status, 7, output)
        self.assertIn(
            "gh was not asked, since no temporary file for its errors could be made", output
        )
        self.assertIn("Permission denied", output)

    def test_a_build_already_on_the_update_host_is_refused_before_the_build(self) -> None:
        # An archive is cached for a year as immutable, so it is never written twice: anything
        # but the host's 404 for this build's zip, an unreachable host included, refuses.
        for answer in ("200", "403", "500", "fail"):
            with self.subTest(answer=answer):
                status, output = self.run_release(
                    FAKE_ARCHIVE_STATUS=answer, **self.signed_settings()
                )
                self.assertEqual(status, 10, output)
                if answer == "fail":
                    # Unreachable says it could not check, not that the build is there.
                    self.assertIn(
                        "could not check whether https://{}/{}".format(DOMAIN, ZIP_OBJECT), output
                    )
                else:
                    self.assertIn("https://{}/{} answered".format(DOMAIN, ZIP_OBJECT), output)
                    self.assertIn("If the run stops after its first upload", output)
                self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        asked = self.calls("curl")[0]
        self.assertIn("--head --output /dev/null", asked)
        self.assertIn("--proto =https", asked)
        self.assertIn("https://{}/{}?release=".format(DOMAIN, ZIP_OBJECT), asked)


class ChangelogRefusals(ReleaseFixture):
    """The notes: which CHANGELOG.md section names the build, as the commit has it."""

    def test_a_build_no_changelog_section_names_is_refused_before_the_build(self) -> None:
        # Unreleased names this build too, and is never the release's notes.
        status, output = self.run_release(BUILD_VERSION="20261225.0100", **self.signed_settings())
        self.assertEqual(status, 11, output)
        self.assertIn("has a bullet naming 0.1.0 (20261225.0100)", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        # A section headed for the version that names another build is not this build's.
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(CHANGELOG.replace("[0.1.0+20261224.0700] - ", "[0.1.0+20261224.0659] - "))
        self.commit_and_push("a label that is not this build's")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 11, output)

    def test_a_section_headed_for_the_build_that_names_it_in_no_bullet_is_refused(self) -> None:
        # The [0.1.0+build] section decides alone: an earlier [0.1.0] section naming the build
        # is no fallback for it.
        changelog = CHANGELOG.replace(NIGHTLY_NOTES, "- Not named here.").replace(
            FIRST_NOTES, "- `0.1.0 (20261224.0700)` named in the older section."
        )
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(changelog)
        self.commit_and_push("a build section that names no build")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 11, output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_a_longer_version_does_not_name_this_one(self) -> None:
        # 10.1.0 (build) ends in 0.1.0 (build), and is another version's build.
        for named in ("10.1.0", "v10.1.0", "0.10.1.0"):
            with self.subTest(named=named):
                changelog = CHANGELOG.replace(
                    "## [0.1.0+20261224.0700] - 2026-12-24\n\n" + NIGHTLY_NOTES,
                    "## [0.1.0] - 2026-12-24\n\n- `{} (20261224.0700)`.".format(named),
                )
                with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
                    handle.write(changelog)
                self.commit_and_push("names " + named)
                status, output = self.run_release(**self.signed_settings())
                self.assertEqual(status, 11, output)

    def test_a_bullet_inside_a_code_block_or_before_more_digits_does_not_name_the_build(
        self,
    ) -> None:
        for bullet in (
            "```\n- `0.1.0 (20261224.0700)` in an example.\n```",
            "- `0.1.0 (20261224.0700)7`, another build.",
            "- `1.2.3-beta-0.1.0 (20261224.0700)`, another version.",
            "- `1.2.3+0.1.0 (20261224.0700)`, another version.",
        ):
            with self.subTest(bullet=bullet):
                with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
                    handle.write(CHANGELOG.replace(NIGHTLY_NOTES, bullet))
                self.commit_and_push("a bullet that does not name the build")
                status, output = self.run_release(**self.signed_settings())
                self.assertEqual(status, 11, output)
        # A fenced block in a section that names the build is kept in its notes.
        notes = "- `0.1.0 (20261224.0700)`.\n\n```\n## [0.1.0] - not a heading\n```"
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(CHANGELOG.replace(NIGHTLY_NOTES, notes))
        self.commit_and_push("a fenced block")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        with open(self.release_path("release-notes.md")) as handle:
            self.assertEqual(handle.read(), notes + "\n")

    def test_a_bullet_in_an_html_comment_does_not_name_the_build_or_reach_the_notes(self) -> None:
        for bullet in (
            "<!-- - `0.1.0 (20261224.0700)` in a comment. -->",
            "<!--\n- `0.1.0 (20261224.0700)` in a comment.\n-->",
        ):
            with self.subTest(bullet=bullet):
                with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
                    handle.write(CHANGELOG.replace(NIGHTLY_NOTES, bullet))
                self.commit_and_push("a bullet in a comment")
                status, output = self.run_release(**self.signed_settings())
                self.assertEqual(status, 11, output)
        # In inline code, <!-- is text: the bullet after it survives.
        notes = "- `0.1.0 (20261224.0700)`, with `<!--` in code.\n- and this one."
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(CHANGELOG.replace(NIGHTLY_NOTES, notes))
        self.commit_and_push("<!-- in inline code")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        with open(self.release_path("release-notes.md")) as handle:
            self.assertEqual(handle.read(), notes + "\n")
        notes = (
            "- `0.1.0 (20261224.0700)`.<!-- a note to self -->\n"
            "<!--\n## [0.1.0] - hidden\n-->\n- more."
        )
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(CHANGELOG.replace(NIGHTLY_NOTES, notes))
        self.commit_and_push("a comment in the notes")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        with open(self.release_path("release-notes.md")) as handle:
            self.assertEqual(handle.read(), "- `0.1.0 (20261224.0700)`.\n- more.\n")

    def notes_written(self) -> str:
        with open(self.release_path("release-notes.md")) as handle:
            return handle.read()

    def test_a_heading_with_nothing_after_its_bracket_still_heads_a_section(self) -> None:
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(
                CHANGELOG.replace(
                    "## [0.1.0+20261224.0700] - 2026-12-24", "## [0.1.0+20261224.0700]"
                ).replace("## [0.1.0] - 2026-12-20", "## [0.1.0]")
            )
        self.commit_and_push("headings with no date")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.notes_written(), NIGHTLY_NOTES + "\n")
        status, output = self.run_release("--dry-run", BUILD_VERSION="20261220.0100")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.notes_written(), FIRST_NOTES + "\n")

    def test_a_pre_block_has_no_headings_or_naming_bullets_and_stays_in_the_notes(self) -> None:
        for bullet in (
            "<pre>\n- `0.1.0 (20261224.0700)` in a pre block.\n</pre>",
            '<PRE class="x">\n## [0.1.0+20261224.0700] - not a heading\n'
            "- `0.1.0 (20261224.0700)`.\n</PRE>",
        ):
            with self.subTest(bullet=bullet):
                with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
                    handle.write(CHANGELOG.replace(NIGHTLY_NOTES, bullet))
                self.commit_and_push("a bullet in a pre block")
                status, output = self.run_release(**self.signed_settings())
                self.assertEqual(status, 11, output)
        # <pre> opens a block only at the start of a line: a bullet that mentions it, before or
        # after the naming bullet, opens nothing, so the section ends at the next heading.
        for mention in (
            "- Quote `<pre>` blocks.\n" + NIGHTLY_NOTES,
            NIGHTLY_NOTES + "\n- Quote `<pre>` and <pre class=x> blocks.",
        ):
            with self.subTest(mention=mention):
                with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
                    handle.write(CHANGELOG.replace(NIGHTLY_NOTES, mention))
                self.commit_and_push("a pre mention in a bullet")
                status, output = self.run_release("--dry-run")
                self.assertEqual(status, 0, output)
                self.assertEqual(self.notes_written(), mention + "\n")
        # Inside a <pre> block a fence is text, so </pre> closes the block and the next heading
        # still ends the section.
        notes = "- `0.1.0 (20261224.0700)`.\n\n<pre>\n```\n</pre>\n- after."
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(CHANGELOG.replace(NIGHTLY_NOTES, notes))
        self.commit_and_push("a fence in a pre block")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.notes_written(), notes + "\n")
        notes = "- `0.1.0 (20261224.0700)`.\n\n<pre>\n## [0.1.0] - kept\n</pre>\n- after."
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(CHANGELOG.replace(NIGHTLY_NOTES, notes))
        self.commit_and_push("a pre block in the notes")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.notes_written(), notes + "\n")

    def test_an_unclosed_backtick_is_text_and_a_comment_after_it_counts(self) -> None:
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(
                CHANGELOG.replace(NIGHTLY_NOTES, "- a ` tick <!-- 0.1.0 (20261224.0700) -->")
            )
        self.commit_and_push("an unclosed backtick")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 11, output)

    def test_a_fence_closes_only_on_its_own_character_and_length(self) -> None:
        # Inside a four-backtick fence, ``` closes nothing; inside a backtick fence, ~~~ closes
        # nothing: the bullet after either is still in the code block.
        for bullet in (
            "````\n```\n- `0.1.0 (20261224.0700)` in an example.\n````",
            "```\n~~~\n- `0.1.0 (20261224.0700)` in an example.\n```",
        ):
            with self.subTest(bullet=bullet):
                with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
                    handle.write(CHANGELOG.replace(NIGHTLY_NOTES, bullet))
                self.commit_and_push("a bullet in a nested fence")
                status, output = self.run_release(**self.signed_settings())
                self.assertEqual(status, 11, output)

    def test_a_changelog_longer_than_a_pipe_still_gives_its_notes(self) -> None:
        # Many older sections after this build's: awk must read to the end, or git show is
        # stopped by SIGPIPE and pipefail turns the notes into a refusal.
        older = "".join(
            "## [0.0.{}] - 2026-01-01\n\n- `0.0.{} (20260101.{:04d})`, {}\n\n".format(
                number, number, number, "an older build. " * 20
            )
            for number in range(1, 1500)
        )
        changelog = CHANGELOG.replace("## [0.1.0] - 2026-12-20", older + "## [0.1.0] - 2026-12-20")
        self.assertGreater(len(changelog), 512 * 1024)
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(changelog)
        self.commit_and_push("a long history")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertNotIn("exit 11:", output)
        with open(self.release_path("release-notes.md")) as handle:
            self.assertEqual(handle.read(), NIGHTLY_NOTES + "\n")

    def test_the_notes_come_from_the_commit_not_the_working_file(self) -> None:
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(
                CHANGELOG.replace(NIGHTLY_NOTES, "- `0.1.0 (20261224.0700)`, uncommitted.")
            )
        status, output = self.run_release("--dry-run", ALLOW_DIRTY="1")
        self.assertEqual(status, 0, output)
        with open(self.release_path("release-notes.md")) as handle:
            self.assertEqual(handle.read(), NIGHTLY_NOTES + "\n")

    def test_a_dry_run_reports_each_of_those_and_carries_on(self) -> None:
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# committed and never pushed\n")
        self.git("commit", "--quiet", "--all", "-m", "not pushed")
        self.git("-C", self.origin, "tag", "v0.1.0-20261225.0100", self.git("rev-parse", "HEAD~1"))
        status, output = self.run_release(
            "--dry-run", BUILD_VERSION="20261225.0100", FAKE_ARCHIVE_STATUS="200"
        )
        self.assertEqual(status, 0, output)
        for code in (8, 9, 10, 11):
            self.assertIn("dry run: a release would stop here with exit {}:".format(code), output)
        self.assertTrue(os.path.exists(self.release_path("index.xml")))
        # Without gh, GitHub cannot be asked; the dry run says so and still carries on.
        status, output = self.run_release(
            "--dry-run",
            BUILD_VERSION="20261225.0100",
            FAKE_GH_AUTH_EXIT="1",
            FAKE_ARCHIVE_STATUS="200",
        )
        self.assertEqual(status, 0, output)
        for code in (7, 10, 11):
            self.assertIn("dry run: a release would stop here with exit {}:".format(code), output)

    def test_a_release_refuses_allow_dirty_before_it_builds(self) -> None:
        status, output = self.run_release(ALLOW_DIRTY="1", **self.signed_settings())
        self.assertEqual(status, 3, output)
        self.assertIn("ALLOW_DIRTY=1 is for --dry-run", output)
        self.assertIn("FATAL (exit 3):", output)
        self.assertEqual(self.calls("gh"), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_dry_run_and_local_together_are_a_usage_error(self) -> None:
        status, output = self.run_release("--dry-run", "--local")
        self.assertEqual(status, 64, output)
        self.assertEqual(self.calls(), [])


class DryRun(ReleaseFixture):
    def test_the_dry_run_builds_ad_hoc_writes_the_feed_and_uploads_nothing(self) -> None:
        status, output = self.run_release(
            "--dry-run", SIGNING_IDENTITY="Developer ID Application: should not be used"
        )
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.built_with(),
            {
                "SIGNING_IDENTITY": "",
                "INSTALL_DIR": "",
                "UPDATE_FEED_URL": "https://{}/index.xml".format(DOMAIN),
                "BUILD_VERSION": BUILD,
                # The token gh hands over reaches no program but gh, and git reads no replacements.
                "GH_TOKEN": "unset",
                "GITHUB_TOKEN": "unset",
                "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_NO_LAZY_FETCH": "1",
            },
        )
        self.assertEqual(self.calls("xcrun"), [], "a dry run notarizes nothing")
        self.assertEqual(self.calls("spctl"), [])
        self.assertEqual(self.calls("wrangler"), [], "a dry run uploads nothing")
        self.assertTrue(os.path.isfile(self.release_path(RELEASE_NAME + ".zip")))
        items = release_feed.read_feed_items(self.release_path("index.xml"))
        self.assertEqual(
            [item["url"] for item in items], ["https://{}/{}".format(DOMAIN, ZIP_OBJECT)]
        )
        self.assertEqual(items[0]["version"], BUILD)
        # The feed item's notes are the section the GitHub release gets, as the commit has it.
        self.assertEqual(items[0]["description"], NIGHTLY_NOTES.strip())
        self.assertIn("starting an empty feed", output)
        # The seven upload commands, printed in order, each in full.
        printed = re.findall(r"^\S*wrangler r2 object put (\S+) .*$", output, re.M)
        self.assertEqual(
            printed,
            [
                BUCKET + "/" + ZIP_OBJECT,
                BUCKET + "/" + DMG_OBJECT,
                BUCKET + "/" + PKG_OBJECT,
                BUCKET + "/Downtimer.dmg",
                BUCKET + "/Downtimer.pkg",
                BUCKET + "/releases/latest.json",
                BUCKET + "/index.xml",
            ],
        )
        self.assertIn("newest   https://{}/Downtimer.dmg".format(DOMAIN), output)
        self.assertIn("download https://{}/{}".format(DOMAIN, DMG_OBJECT), output)
        self.assertIn("newest   https://{}/Downtimer.pkg".format(DOMAIN), output)
        self.assertIn("install  https://{}/{}".format(DOMAIN, PKG_OBJECT), output)
        for line in re.findall(r"^\S*wrangler r2 object put .*$", output, re.M):
            self.assertTrue(line.rstrip().endswith("--remote"), line)

    def test_without_build_version_the_script_picks_the_build_and_hands_it_to_build_sh(
        self,
    ) -> None:
        # Unset, the UTC time, chosen once, by the script; an unset variable is not exported, so
        # build.sh sees it only if the script hands it over.
        status, output = self.run_release("--dry-run", BUILD_VERSION=UNSET)
        self.assertEqual(status, 0, output)
        build = self.built_with()["BUILD_VERSION"]
        self.assertRegex(build, r"^\d{8}\.\d{4}$")
        self.assertIn("Downtimer-0.1.0-{}.zip".format(build), output)
        self.assertIn("dry run: a release would stop here with exit 11:", output)

    def test_the_dry_run_builds_the_dmg_ad_hoc_and_verifies_it(self) -> None:
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        dmg = self.release_path(RELEASE_NAME + ".dmg")
        hdiutil = self.calls("hdiutil")
        uncompressed = self.release_path("dmg-uncompressed.dmg")
        self.assertEqual(len(hdiutil), 3, hdiutil)
        self.assertEqual(
            hdiutil[0],
            "hdiutil create -fs APFS -format UDRO -volname Downtimer -srcfolder {} {}".format(
                self.release_path("dmg-root"), uncompressed
            ),
        )
        # Two steps on purpose: create writing ULMO itself made a larger image of the same app.
        self.assertEqual(
            hdiutil[1], "hdiutil convert {} -format ULMO -o {}".format(uncompressed, dmg)
        )
        self.assertEqual(hdiutil[2], "hdiutil verify " + dmg)
        self.assertEqual(self.calls("codesign"), ["codesign --sign - --timestamp=none " + dmg])
        self.assertFalse(os.path.exists(self.release_path("dmg-root")), "staging is removed")
        self.assertFalse(os.path.exists(uncompressed), "the uncompressed image is removed")

    def test_a_dmg_that_does_not_compress_stops_the_release(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_CONVERT_EXIT="1")
        self.assertEqual(status, 23, output)
        self.assertIn("hdiutil could not compress", output)
        self.assertEqual(self.calls("codesign"), [])

    def test_a_dmg_that_does_not_verify_stops_the_release(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_VERIFY_EXIT="1")
        self.assertEqual(status, 24, output)
        self.assertEqual(self.calls("codesign"), [])

    def test_the_dmg_holds_the_app_alone_with_no_applications_link(self) -> None:
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        with open(self.log + ".dmg-root") as handle:
            self.assertEqual(handle.read().split("\n"), ["Downtimer.app", ""])

    def test_what_the_downtimer_autopkg_recipe_reads_keeps_its_shape(self) -> None:
        # The owner's AutoPkg recipe, Downtimer.download.recipe in another repository, reads these:
        # the feed's zip enclosure (SparkleUpdateInfoProvider), the pointer's "dmg" with the regex
        # below, the versioned disk image's path, the GitHub release's .dmg asset (its sha256
        # digest), and Downtimer.app at the image's root (InstallFromDMG). Changing any breaks it.
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        with open(self.release_path("latest.json")) as handle:
            pointer = handle.read()
        found = re.search(
            r'"dmg":\s*"(?P<dmg_path>/releases/(?P<version>[^/"]+)/(?P<build>[^/"]+)/[^/"]+\.dmg)"',
            pointer,
        )
        assert found is not None, pointer
        self.assertEqual(found.group("dmg_path"), "/" + DMG_OBJECT)
        self.assertEqual((found.group("version"), found.group("build")), ("0.1.0", BUILD))
        self.assertEqual(DMG_OBJECT, "releases/0.1.0/{0}/Downtimer-0.1.0-{0}.dmg".format(BUILD))
        self.assertIn("wrangler r2 object put {}/{} ".format(BUCKET, DMG_OBJECT), output)
        items = release_feed.read_feed_items(self.release_path("index.xml"))
        self.assertEqual(items[0]["url"], "https://{}/{}".format(DOMAIN, ZIP_OBJECT))
        release = re.search(r"^\(cd .* && gh release create (.*)\)$", output, re.M)
        assert release is not None, output
        self.assertIn(" {}.dmg ".format(RELEASE_NAME), " " + release.group(1) + " ")
        with open(self.log + ".dmg-root") as handle:
            self.assertEqual(handle.read().split("\n"), ["Downtimer.app", ""])

    def test_the_dry_run_builds_the_pkg_unsigned_for_two_destinations_on_apple_silicon(
        self,
    ) -> None:
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        work = self.release_path("pkg-work")
        pkg = self.release_path(RELEASE_NAME + ".pkg")
        self.assertEqual(
            self.calls("pkgbuild"),
            [
                "pkgbuild --analyze --root {0}/root {0}/component.plist".format(work),
                "pkgbuild --root {0}/root --component-plist {0}/component.plist --identifier "
                "com.github.arubdesu.pkg.downtimer --version 0.1.0.{1} --install-location / "
                "--ownership recommended {0}/Downtimer-component.pkg".format(work, BUILD),
            ],
        )
        self.assertEqual(
            self.calls("productbuild"),
            [
                "productbuild --synthesize --product {0}/requirements.plist --package "
                "{0}/Downtimer-component.pkg {0}/Distribution".format(work),
                # The receipt's version carries the build, so receipts order nightlies.
                "productbuild --distribution {0}/Distribution --package-path {0} --version "
                "0.1.0.{2} {1}".format(work, pkg, BUILD),
            ],
        )
        self.assertEqual(self.calls("productsign"), [], "a dry run signs no package")
        self.assertIn("dry run: not signing, notarizing, stapling or assessing " + pkg, output)
        self.assertTrue(os.path.isfile(pkg))
        self.assertFalse(os.path.exists(work), "the package's staging is removed")
        # Relocation is off for the app and the bundle nested in it.
        with open(self.log + ".component.plist", "rb") as handle:
            bundles = plistlib.load(handle)
        self.assertEqual(bundles[0]["BundleIsRelocatable"], False)
        self.assertEqual(bundles[0]["ChildBundles"][0]["BundleIsRelocatable"], False)
        # The Distribution productbuild was given: its title, the home folder and the whole
        # computer and no other volume, nothing to customize, Apple silicon and macOS 13 alone.
        distribution = ElementTree.parse(self.log + ".Distribution").getroot()
        self.assertEqual(distribution.findtext("title"), "Downtimer")
        domains = distribution.find("domains")
        assert domains is not None
        self.assertEqual(
            domains.attrib,
            {
                "enable_localSystem": "true",
                "enable_anywhere": "false",
                "enable_currentUserHome": "true",
            },
        )
        options = distribution.find("options")
        assert options is not None
        self.assertEqual(options.get("hostArchitectures"), "arm64")
        self.assertEqual(options.get("customize"), "never")
        minimum = distribution.find("volume-check/allowed-os-versions/os-version")
        assert minimum is not None
        self.assertEqual(minimum.get("min"), "13.0")

    def test_a_distribution_that_is_not_arm64_alone_stops_the_release(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_HOST_ARCHITECTURES="arm64,x86_64")
        self.assertEqual(status, 31, output)
        self.assertIn("hostArchitectures is not arm64 alone", output)
        self.assertEqual(self.calls("wrangler"), [])

    def test_the_requirements_are_packaging_product_requirements(self) -> None:
        # swiftpkg reads packaging/product-requirements.plist and the release writes its own from
        # build-info.plist, so the two packages offer the same destinations on the same Macs.
        with open(os.path.join(REPO_ROOT, "packaging", "build-info.plist"), "rb") as handle:
            minimum = plistlib.load(handle)["min-os-version"]
        requirements_path = os.path.join(REPO_ROOT, "packaging", "product-requirements.plist")
        with open(requirements_path, "rb") as handle:
            requirements = plistlib.load(handle)
        self.assertEqual(requirements, {"arch": ["arm64"], "home": True, "os": [minimum]})
        with open(os.path.join(REPO_ROOT, "tools", "release.sh")) as handle:
            script = handle.read()
        self.assertIn('{"arch": ["arm64"], "home": True, "os": [sys.argv[2]]}', script)

    def test_a_package_version_that_is_not_build_shs_is_refused_before_the_build(self) -> None:
        build_info = os.path.join(self.root, "packaging", "build-info.plist")
        with open(build_info) as handle:
            text = handle.read()
        with open(build_info, "w") as handle:
            handle.write(text.replace("<string>0.1.0</string>", "<string>0.0.9</string>"))
        self.commit_and_push("a package version behind")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 6, output)
        self.assertIn("build-info.plist's version is '0.0.9', not build.sh's 0.1.0", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))

    def test_no_dmg_skips_every_disk_image_step(self) -> None:
        status, output = self.run_release("--dry-run", "--no-dmg")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.calls("hdiutil"), [])
        self.assertEqual(self.calls("codesign"), [])
        self.assertNotIn(".dmg", output)

    def test_the_pointer_names_this_release_and_its_dmg(self) -> None:
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.pointer(),
            {
                "version": "0.1.0",
                "build": BUILD,
                "zip": "/" + ZIP_OBJECT,
                "dmg": "/" + DMG_OBJECT,
                "pkg": "/" + PKG_OBJECT,
            },
        )

    def test_no_dmg_writes_a_pointer_with_no_dmg(self) -> None:
        status, output = self.run_release("--dry-run", "--no-dmg")
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.pointer(),
            {
                "version": "0.1.0",
                "build": BUILD,
                "zip": "/" + ZIP_OBJECT,
                "dmg": None,
                "pkg": "/" + PKG_OBJECT,
            },
        )
        printed = re.findall(r"^\S*wrangler r2 object put (\S+) .*$", output, re.M)
        self.assertEqual(
            printed,
            [
                BUCKET + "/" + ZIP_OBJECT,
                BUCKET + "/" + PKG_OBJECT,
                BUCKET + "/Downtimer.pkg",
                BUCKET + "/releases/latest.json",
                BUCKET + "/index.xml",
            ],
        )

    def test_the_live_feed_is_kept_and_a_failed_fetch_stops_the_release(self) -> None:
        live = os.path.join(self.directory, "live.xml")
        earlier = {
            "title": "Downtimer 0.0.9",
            "pubDate": "Sat, 12 Dec 2026 00:00:00 GMT",
            "version": "20261212.1200",
            "shortVersionString": "0.0.9",
            "minimumSystemVersion": "13.0",
            "url": "https://{}/Downtimer-0.0.9-20261212.1200.zip".format(DOMAIN),
            "length": "1",
            "edSignature": "c2ln",
        }
        with open(live, "w") as handle:
            handle.write(release_feed.render_feed([earlier]))
        status, output = self.run_release("--dry-run", FAKE_FEED=live, FAKE_HTTP_STATUS="200")
        self.assertEqual(status, 0, output)
        items = release_feed.read_feed_items(self.release_path("index.xml"))
        self.assertEqual([item["version"] for item in items], [BUILD, "20261212.1200"])
        # The new build's enclosure is its versioned path; the earlier one keeps its flat URL.
        self.assertEqual(
            [item["url"] for item in items],
            ["https://{}/{}".format(DOMAIN, ZIP_OBJECT), earlier["url"]],
        )
        self.assertEqual(items[1], earlier)
        fetched = self.calls("curl")[-1]
        self.assertIn("--proto =https", fetched)
        self.assertIn("https://{}/index.xml?release=".format(DOMAIN), fetched)
        status, output = self.run_release("--dry-run", FAKE_HTTP_STATUS="500")
        self.assertEqual(status, 40, output)

    def test_a_200_that_is_not_an_appcast_stops_before_the_feed_is_written(self) -> None:
        live = os.path.join(self.directory, "live.html")
        with open(live, "w") as handle:
            handle.write("<html><body>Just a moment...</body></html>")
        status, output = self.run_release("--dry-run", FAKE_FEED=live, FAKE_HTTP_STATUS="200")
        self.assertEqual(status, 41, output)
        self.assertIn("not an appcast", output)

    def test_only_a_404_is_an_empty_feed(self) -> None:
        status, output = self.run_release("--dry-run", FAKE_HTTP_STATUS="404")
        self.assertEqual(status, 0, output)
        self.assertEqual(len(release_feed.read_feed_items(self.release_path("index.xml"))), 1)
        # A 403 refuses the request; it does not say the feed is absent, and a feed written
        # from nothing would drop every earlier item.
        status, output = self.run_release("--dry-run", FAKE_HTTP_STATUS="403")
        self.assertEqual(status, 40, output)
        self.assertIn("answered 403; only 404 is an empty feed", output)
        self.assertFalse(os.path.exists(self.release_path("latest.json")))
        self.assertFalse(
            os.path.exists(os.path.join(self.root, "build", "release.lock")),
            "a run that stops removes its lock",
        )

    def test_a_404_body_that_cannot_be_removed_stops_with_its_own_code(self) -> None:
        # A 404's body is not a feed; when it cannot be removed, the run stops rather than
        # building the feed on top of it.
        status, output = self.run_release(
            "--dry-run", FAKE_HTTP_STATUS="404", FAKE_FEED_AS_FOLDER="1"
        )
        self.assertEqual(status, 39, output)
        self.assertIn("could not remove the 404 answer's body", output)
        self.assertFalse(os.path.exists(self.release_path("latest.json")))

    def test_a_second_release_while_one_holds_the_lock_changes_nothing(self) -> None:
        lock = os.path.join(self.root, "build", "release.lock")
        os.makedirs(lock)
        sentinel = self.release_path("index.xml")
        os.makedirs(os.path.dirname(sentinel))
        with open(sentinel, "w") as handle:
            handle.write("the first run's feed")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 12, output)
        self.assertIn("another release holds", output)
        with open(sentinel) as handle:
            self.assertEqual(handle.read(), "the first run's feed")
        self.assertTrue(os.path.isdir(lock), "the holder's lock is not removed by the refused run")
        os.rmdir(lock)
        shutil.rmtree(os.path.join(self.root, "build"))
        with open(os.path.join(self.root, "build"), "w") as handle:
            handle.write("a file where the folder goes")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 12, output)
        self.assertIn("could not create", output)
        self.assertNotIn("another release holds", output)
        os.remove(os.path.join(self.root, "build"))
        # A build/release that cannot be emptied: it holds a read-only folder with a file in it.
        stuck = self.release_path("stuck")
        os.makedirs(stuck)
        with open(os.path.join(stuck, "kept"), "w") as handle:
            handle.write("a file rm cannot remove")
        os.chmod(stuck, 0o555)
        try:
            status, output = self.run_release("--dry-run")
        finally:
            os.chmod(stuck, 0o755)
        self.assertEqual(status, 12, output)
        self.assertIn("could not empty and recreate", output)
        self.assertFalse(os.path.exists(lock), "a run refused at setup removes its lock")
        shutil.rmtree(self.release_path(""))
        os.makedirs(lock)
        os.rmdir(lock)
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertFalse(os.path.exists(lock), "a finished run removes its lock")


class SignedRelease(ReleaseFixture):
    """The signed path with every outward-facing program faked; nothing leaves the fixture."""

    def test_each_upload_waits_for_return_and_the_pointer_and_feed_follow_the_release(
        self,
    ) -> None:
        status, output = self.run_release(stdin=EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.built_with()["SIGNING_IDENTITY"], self.signed_settings()["SIGNING_IDENTITY"]
        )
        uploads = [line for line in self.calls("wrangler")]
        archive = "--cache-control max-age=31536000, immutable --remote"
        self.assertEqual(
            uploads,
            [
                "wrangler r2 object put {}/{} --file {} --content-type application/zip {}".format(
                    BUCKET, ZIP_OBJECT, self.release_path(RELEASE_NAME + ".zip"), archive
                ),
                "wrangler r2 object put {}/{} --file {} --content-type "
                "application/x-apple-diskimage {}".format(
                    BUCKET, DMG_OBJECT, self.release_path(RELEASE_NAME + ".dmg"), archive
                ),
                "wrangler r2 object put {}/{} --file {} --content-type "
                "application/octet-stream {}".format(
                    BUCKET, PKG_OBJECT, self.release_path(RELEASE_NAME + ".pkg"), archive
                ),
                # After the GitHub release: the same files again under the splash page's stable
                # names, cached like the feed.
                "wrangler r2 object put {}/Downtimer.dmg --file {} --content-type "
                "application/x-apple-diskimage --cache-control max-age=300 --remote".format(
                    BUCKET, self.release_path(RELEASE_NAME + ".dmg")
                ),
                "wrangler r2 object put {}/Downtimer.pkg --file {} --content-type "
                "application/octet-stream --cache-control max-age=300 --remote".format(
                    BUCKET, self.release_path(RELEASE_NAME + ".pkg")
                ),
                # The pointer after every archive it names and the copies, and the feed last.
                "wrangler r2 object put {}/releases/latest.json --file {} --content-type "
                "application/json --cache-control max-age=300 --remote".format(
                    BUCKET, self.release_path("latest.json")
                ),
                "wrangler r2 object put {}/index.xml --file {} --content-type application/xml "
                "--cache-control max-age=300 --remote".format(
                    BUCKET, self.release_path("index.xml")
                ),
            ],
        )
        with open(self.log) as handle:
            working = re.findall(r"^cwd (.*)$", handle.read(), re.M)
        self.assertEqual(set(working), {self.release_path("").rstrip("/")})
        # The order AutoPkg recipes and the app rely on: the archives, then the tag and the
        # GitHub release, then the root copies, the pointer and the feed, so whoever reads the
        # pointer or the feed finds the build's archives and its GitHub release with its assets.
        steps = [
            line.split(" ")[4] if line.startswith("wrangler ") else " ".join(line.split(" ")[:3])
            for line in self.calls()
            if line.startswith("wrangler ")
            or line.startswith("gh release create")
            or (line.startswith("gh api") and "git/tags -f" in line)
        ]
        self.assertEqual(
            steps,
            [
                BUCKET + "/" + ZIP_OBJECT,
                BUCKET + "/" + DMG_OBJECT,
                BUCKET + "/" + PKG_OBJECT,
                "gh api --hostname",
                "gh release create",
                BUCKET + "/Downtimer.dmg",
                BUCKET + "/Downtimer.pkg",
                BUCKET + "/releases/latest.json",
                BUCKET + "/index.xml",
            ],
        )

    def test_the_app_the_dmg_and_the_pkg_are_each_notarized_stapled_and_assessed(self) -> None:
        status, output = self.run_release(stdin=EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 0, output)
        # The release's own copy of the bundle, in build/release, not build/Downtimer.app.
        app = self.release_path("Downtimer.app")
        dmg = self.release_path(RELEASE_NAME + ".dmg")
        pkg = self.release_path(RELEASE_NAME + ".pkg")
        xcrun = self.calls("xcrun")
        self.assertEqual(
            [line.split(" ")[1:4] for line in xcrun],
            [
                ["notarytool", "submit", self.release_path("notarize-" + RELEASE_NAME + ".zip")],
                ["stapler", "staple", app],
                ["stapler", "validate", app],
                ["notarytool", "submit", dmg],
                ["stapler", "staple", dmg],
                ["stapler", "validate", dmg],
                ["notarytool", "submit", pkg],
                ["stapler", "staple", pkg],
                ["stapler", "validate", pkg],
            ],
        )
        for submit in (line for line in xcrun if " submit " in line):
            self.assertIn("--keychain-profile fixture-profile --wait --output-format json", submit)
        self.assertEqual(
            self.calls("spctl"),
            [
                "spctl --assess --type execute --verbose=2 " + app,
                "spctl --assess --type open --context context:primary-signature -vv " + dmg,
                "spctl --assess --type install --verbose=2 " + pkg,
            ],
        )
        # Signed with build-info.plist's Installer identity, from the unsigned product.
        self.assertEqual(
            self.calls("productsign"),
            [
                "productsign --sign Developer ID Installer: Allister Banks (4H5SXJ6NRT) "
                "--timestamp {} {}".format(self.release_path("pkg-work/unsigned.pkg"), pkg)
            ],
        )
        self.assertEqual(
            self.calls("codesign"),
            [
                "codesign --sign {} --timestamp {}".format(
                    self.signed_settings()["SIGNING_IDENTITY"], dmg
                )
            ],
        )

    def test_a_pkg_productsign_cannot_sign_stops_before_its_notarization(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_PRODUCTSIGN_EXIT="1", **self.signed_settings()
        )
        self.assertEqual(status, 32, output)
        self.assertIn("packaging/build-info.plist's Installer identity", output)
        self.assertFalse(any(".pkg" in line for line in self.calls("xcrun")))
        self.assertEqual(self.calls("wrangler"), [])

    def test_no_dmg_notarizes_the_app_and_the_pkg_and_uploads_five_files(self) -> None:
        status, output = self.run_release("--no-dmg", stdin="\n" * 7, **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(len([line for line in self.calls("xcrun") if " submit " in line]), 2)
        self.assertEqual(
            [line.split(" ")[4] for line in self.calls("wrangler")],
            [
                BUCKET + "/" + ZIP_OBJECT,
                BUCKET + "/" + PKG_OBJECT,
                BUCKET + "/Downtimer.pkg",
                BUCKET + "/releases/latest.json",
                BUCKET + "/index.xml",
            ],
        )

    def test_a_rejected_submission_prints_its_log_and_uploads_nothing(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_NOTARY_STATUS="Invalid", **self.signed_settings()
        )
        self.assertEqual(status, 18, output)
        self.assertIn("fixture log", output)
        self.assertEqual(self.calls("wrangler"), [])

    def test_no_return_means_no_upload(self) -> None:
        status, output = self.run_release(stdin="", **self.signed_settings())
        self.assertEqual(status, 43, output)
        self.assertEqual(self.calls("wrangler"), [])
        self.assertEqual(self.tags(self.origin), [], "a run that stops before the tag makes none")
        self.assertEqual(
            self.calls("gh"), self.github_checks(), "nothing but the checks reached gh"
        )

    def test_the_pkg_waits_for_its_own_return_and_the_tag_waits_behind_it(self) -> None:
        status, output = self.run_release(stdin="\n\n", **self.signed_settings())
        self.assertEqual(status, 45, output)
        self.assertIn("no confirmation for " + PKG_OBJECT, output)
        uploaded = [line.split(" ")[4] for line in self.calls("wrangler")]
        self.assertEqual(uploaded, [BUCKET + "/" + ZIP_OBJECT, BUCKET + "/" + DMG_OBJECT])
        self.assertEqual(self.tags(self.origin), [])

    def test_the_stable_dmg_waits_for_the_release_and_its_own_return(self) -> None:
        status, output = self.run_release(stdin="\n" * 5, **self.signed_settings())
        self.assertEqual(status, 49, output)
        self.assertIn("no confirmation for Downtimer.dmg", output)
        self.assertIn("the tag {} and its GitHub release are made".format(TAG), output)
        uploaded = [line.split(" ")[4] for line in self.calls("wrangler")]
        self.assertEqual(uploaded[-1], BUCKET + "/" + PKG_OBJECT)

    def test_the_feed_waits_behind_the_pointer_and_its_own_return(self) -> None:
        status, output = self.run_release(stdin="\n" * 8, **self.signed_settings())
        self.assertEqual(status, 52, output)
        self.assertIn("no confirmation for index.xml", output)
        uploaded = [line.split(" ")[4] for line in self.calls("wrangler")]
        self.assertEqual(uploaded[-1], BUCKET + "/releases/latest.json")
        self.assertNotIn(BUCKET + "/index.xml", uploaded)

    def test_only_an_empty_line_goes_ahead(self) -> None:
        # "no", or anything else typed, stops with the step's code, as end of input does.
        status, output = self.run_release(stdin="no\n" + EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 43, output)
        self.assertIn("answered 'no'; only Return goes ahead", output)
        self.assertEqual(self.calls("wrangler"), [])
        # Spaces or a tab alone are an answer too, kept as typed.
        for typed in ("  ", "\t"):
            with self.subTest(typed=typed):
                status, output = self.run_release(
                    stdin=typed + "\n" + EVERY_RETURN, **self.signed_settings()
                )
                self.assertEqual(status, 43, output)
                self.assertIn("answered '{}'; only Return goes ahead".format(typed), output)
                self.assertEqual(self.calls("wrangler"), [])


class GitHubFixture(ReleaseFixture):
    """The GitHub release's command and files, for the classes below. The tag and release tests
    are several classes because the suite's workers take one class at a time."""

    def gh_release(
        self, *assets: str, prerelease: bool = True, notes: str = "", commit: str = ""
    ) -> str:
        """The release command for `commit`, HEAD unless given."""
        return " ".join(
            [
                "gh release create",
                TAG,
                *assets,
                "--repo",
                "github.com/" + GITHUB_REPO,
                "--verify-tag",
                "--target",
                commit or self.git("rev-parse", "HEAD"),
                "--title",
                "Downtimer 0.1.0 ({})".format(BUILD),
                "--notes-file",
                notes or self.release_path("release-notes.md"),
            ]
            + (["--prerelease"] if prerelease else [])
        )

    def notes(self) -> str:
        with open(self.release_path("release-notes.md")) as handle:
            return handle.read()

    def released(self) -> str:
        """The last gh release create; after it the run reads the tag once more."""
        return [call for call in self.calls("gh") if call.startswith("gh release create")][-1]

    def assets(self) -> List[str]:
        """The archives as gh is given them: by name, from build/release, since gh reads a # in a
        path as the start of a label."""
        return [RELEASE_NAME + ".pkg", RELEASE_NAME + ".dmg", RELEASE_NAME + ".zip"]


class TagAndGitHubRelease(GitHubFixture):
    """After the archives and before the root copies, the pointer and the feed: the annotated tag,
    made through GitHub's API after Return, then the GitHub release after Return."""

    def test_a_release_tags_the_built_commit_on_github_and_creates_the_github_release(
        self,
    ) -> None:
        commit = self.git("rev-parse", "HEAD")
        status, output = self.run_release(stdin=EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 0, output)
        # Annotated, on the commit that was built, on GitHub alone: git makes and pushes nothing.
        self.assertEqual(self.tags(self.origin), [TAG])
        self.assertEqual(self.tags(), [])
        self.assertEqual(self.git("-C", self.origin, "cat-file", "-t", TAG), "tag")
        self.assertEqual(self.git("-C", self.origin, "rev-parse", TAG + "^{commit}"), commit)
        self.assertEqual(
            [line for line in self.calls("git") if " tag" in line or " push" in line], []
        )
        release = self.gh_release(*self.assets())
        # The checks before the build; after the Return of the first upload, main and the tag
        # again; after the tag's Return, the checks again, the tag object and its ref; the read
        # back; after the release's Return, the read again; the release; the read once more, so a
        # tag moved while the release was made is reported.
        self.assertEqual(
            self.calls("gh"),
            self.github_checks()
            + self.rechecks()
            + self.tag_creation()
            + self.tag_checks()
            + self.tag_checks()
            + [release]
            + [
                "gh release view {} --repo github.com/{} --json isDraft,assets "
                "--jq .isDraft, .assets[].name".format(TAG, GITHUB_REPO)
            ]
            + self.tag_checks(),
        )
        # The token gh handed over is passed on, never printed or logged.
        with open(self.log) as handle:
            self.assertNotIn("fixture-token", handle.read() + output)
        self.assertFalse(os.path.exists(self.recovery_file()), "a finished release removes it")
        self.assertEqual(self.notes(), NIGHTLY_NOTES + "\n")
        # The package, then the tag, then the release, then the pointer.
        calls = self.calls()
        pkg = max(index for index, line in enumerate(calls) if "/" + PKG_OBJECT + " " in line)
        made = calls.index(self.tag_creation()[2])
        pointer = max(index for index, line in enumerate(calls) if "/latest.json " in line)
        self.assertLess(pkg, made)
        self.assertLess(made, calls.index(release))
        self.assertLess(calls.index(release), pointer)
        # The recovery file is named as soon as the tag is made, and the release command is
        # printed only once the tag is read back and judged.
        named = "{} has the commands that check the tag and make the release".format(
            self.recovery_file()
        )
        self.assertLess(output.index("made the tag {} on GitHub".format(TAG)), output.index(named))
        self.assertLess(output.index(named), output.index("the tag {} on GitHub names".format(TAG)))
        self.assertLess(
            output.index("the tag {} on GitHub names".format(TAG)),
            output.index("gh release create " + TAG),
        )
        self.assertIn(
            "release  https://github.com/{}/releases/tag/{}".format(GITHUB_REPO, TAG), output
        )

    def test_an_operators_gh_host_never_redirects_gh(self) -> None:
        # The fake gh answers only for github.com.
        status, output = self.run_release(
            stdin=EVERY_RETURN, GH_HOST="github.example.invalid", **self.signed_settings()
        )
        self.assertEqual(status, 0, output)
        self.assertEqual(self.tags(self.origin), [TAG])

    def test_no_dmg_attaches_the_pkg_and_the_zip(self) -> None:
        status, output = self.run_release("--no-dmg", stdin="\n" * 7, **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(
            self.released(), self.gh_release(RELEASE_NAME + ".pkg", RELEASE_NAME + ".zip")
        )

    def set_version(self, version: str) -> None:
        """build.sh's APP_VERSION and the package's version, which a release holds equal."""
        build_sh = os.path.join(self.root, "build.sh")
        with open(build_sh) as handle:
            script = handle.read()
        with open(build_sh, "w") as handle:
            handle.write(script.replace('APP_VERSION="0.1.0"', 'APP_VERSION="{}"'.format(version)))
        self.set_package_version(version)

    def set_package_version(self, version: str) -> None:
        build_info = os.path.join(self.root, "packaging", "build-info.plist")
        with open(build_info) as handle:
            text = handle.read()
        with open(build_info, "w") as handle:
            handle.write(
                text.replace("<string>0.1.0</string>", "<string>{}</string>".format(version))
            )

    def test_from_1_0_the_release_is_not_a_prerelease(self) -> None:
        self.set_version("1.0.0")
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            section = "## [1.0.0] - 2026-12-25\n\n- `1.0.0 ({})`, stable.\n\n".format(BUILD)
            handle.write(CHANGELOG.replace("## [Unreleased]", section + "## [Unreleased]"))
        self.commit_and_push("1.0.0")
        status, output = self.run_release(stdin=EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 0, output)
        created = self.released()
        self.assertIn("gh release create v1.0.0-{} ".format(BUILD), created)
        self.assertNotIn("--prerelease", created)
        self.assertEqual(self.notes(), "- `1.0.0 ({})`, stable.\n".format(BUILD))

    def test_a_semver_prerelease_version_is_a_prerelease_and_gh_runs_in_build_release(
        self,
    ) -> None:
        self.set_version("1.0.0-rc.1")
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            section = "## [1.0.0-rc.1] - 2026-12-25\n\n- `1.0.0-rc.1 ({})`.\n\n".format(BUILD)
            handle.write(CHANGELOG.replace("## [Unreleased]", section + "## [Unreleased]"))
        self.commit_and_push("1.0.0-rc.1")
        status, output = self.run_release(stdin=EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 0, output)
        created = self.released()
        self.assertIn(
            "gh release create v1.0.0-rc.1-{} Downtimer-1.0.0-rc.1-".format(BUILD), created
        )
        self.assertTrue(created.endswith(" --prerelease"), created)
        calls = self.calls()
        self.assertEqual(
            calls[calls.index(created) + 1], "cwd " + os.path.join(self.root, "build", "release")
        )

    def test_the_notes_are_the_section_that_names_this_build(self) -> None:
        status, output = self.run_release("--dry-run", BUILD_VERSION="20261220.0100")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.notes(), FIRST_NOTES + "\n")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.notes(), NIGHTLY_NOTES + "\n")

    def test_the_build_s_own_section_wins_over_an_earlier_one_that_names_it(self) -> None:
        # An older-format [0.1.0] section above the [0.1.0+build] one, naming the build in a
        # bullet too: the section labeled for the build is the release's.
        earlier = "## [0.1.0] - 2026-12-25\n\n- Also mentions `0.1.0 (20261224.0700)`.\n\n"
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(
                CHANGELOG.replace("## [0.1.0+20261224.0700]", earlier + "## [0.1.0+20261224.0700]")
            )
        self.commit_and_push("an earlier section that names the build")
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.notes(), NIGHTLY_NOTES + "\n")

    def test_a_passing_mention_outside_a_bullet_does_not_name_the_build(self) -> None:
        changelog = CHANGELOG.replace(
            "## [0.1.0+20261224.0700] - 2026-12-24\n\n" + NIGHTLY_NOTES,
            "## [0.1.0] - 2026-12-24\n\nThe build after this one, 0.1.0 (20261224.0700), is "
            "not in this section.\n\n- Something else.",
        )
        with open(os.path.join(self.root, "CHANGELOG.md"), "w") as handle:
            handle.write(changelog)
        self.commit_and_push("a passing mention")
        status, output = self.run_release(**self.signed_settings())
        self.assertEqual(status, 11, output)


class TagChecks(GitHubFixture):
    """What stops the tag or the release after the archives, and what the dry run prints."""

    def test_a_tag_on_github_that_names_another_commit_stops_before_the_release(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_TAGGED="0" * 40, **self.signed_settings()
        )
        self.assertEqual(status, 47, output)
        self.assertIn("naming {}, not an annotated tag".format("0" * 40), output)
        self.assertIn(
            "gh api --hostname github.com -X DELETE repos/{}/git/refs/tags/{}".format(
                GITHUB_REPO, TAG
            ),
            output,
        )
        self.assertNotIn("release create", "\n".join(self.calls("gh")))
        self.assertEqual(self.tags(self.origin), [TAG])

    def test_the_dry_run_prints_the_tag_and_release_and_runs_none(self) -> None:
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)
        # Pasteable as printed: the host named, the tag object's sha read from the variable the
        # first line sets.
        self.assertIn(
            'TAG_OBJECT="$(gh api --hostname github.com repos/{}/git/tags -f tag={} '
            "-f message=Downtimer\\ 0.1.0\\ \\({}\\) -f object={} -f type=commit "
            '--jq .sha)"\n'.format(GITHUB_REPO, TAG, BUILD, self.git("rev-parse", "HEAD")),
            output,
        )
        self.assertIn(
            "gh api --hostname github.com repos/{}/git/refs -f ref=refs/tags/{} "
            '-f sha="$TAG_OBJECT"\n'.format(GITHUB_REPO, TAG),
            output,
        )
        self.assertFalse(os.path.exists(self.recovery_file()), "a dry run writes none")
        self.assertIn("dry run: no tag made", output)
        self.assertRegex(
            output,
            r"(?m)^\(cd \S+/build/release && gh release create {} .* --repo github\.com/{} "
            r".*--prerelease\)$".format(re.escape(TAG), re.escape(GITHUB_REPO)),
        )
        self.assertEqual(self.tags(self.origin), [])
        self.assertEqual(self.calls("gh"), self.github_checks())


class TagPrompts(GitHubFixture):
    """The tag's prompt: declined, interrupted, or answered after GitHub changed."""

    def test_a_declined_tag_makes_no_tag_and_no_release(self) -> None:
        for typed in ("", "no\n\n", " \n\n"):
            with self.subTest(typed=typed):
                self.clear_recovery()
                status, output = self.run_release(stdin="\n" * 3 + typed, **self.signed_settings())
                self.assertEqual(status, 46, output)
                self.assertIn("no confirmation for the tag {}".format(TAG), output)
                self.assertEqual(self.tags(self.origin), [])
                self.assertNotIn("/git/tags ", "\n".join(self.calls("gh")))

    def test_ctrl_c_at_the_tag_prompt_stops_with_its_code_and_makes_no_tag(self) -> None:
        status, output = self.interrupt_release(
            "\n" * 3, "Return to make the tag", **self.signed_settings()
        )
        self.assertEqual(status, 46, output)
        self.assertIn("no confirmation for the tag {}".format(TAG), output)
        self.assertEqual(self.tags(self.origin), [])

    def test_the_checks_are_asked_again_after_the_tags_return(self) -> None:
        # The prompt can wait any length of time: a tag made meanwhile, or a main that no longer
        # contains the commit, stops the run before it makes a tag.
        def tag_meanwhile() -> None:
            self.tag_on_github()

        status, output = self.return_after("\n" * 3, "Return to make the tag", tag_meanwhile)
        self.assertEqual(status, 46, output)
        self.assertIn("GitHub has a tag {} now".format(TAG), output)
        self.assertNotIn("/git/tags ", "\n".join(self.calls("gh")))
        self.git("-C", self.origin, "tag", "-d", TAG)
        os.remove(self.log)
        self.clear_recovery()

        def main_moves() -> None:
            tree = self.git("rev-parse", "HEAD^{tree}")
            other = self.git("-C", self.origin, "commit-tree", tree, "-m", "another history")
            self.git("-C", self.origin, "update-ref", "refs/heads/main", other)

        status, output = self.return_after("\n" * 3, "Return to make the tag", main_moves)
        self.assertEqual(status, 46, output)
        self.assertIn("no longer shows", output)
        self.assertEqual(self.tags(self.origin), [])
        self.assertNotIn("/git/tags ", "\n".join(self.calls("gh")))


class TagMadeAndRead(GitHubFixture):
    """The tag's two API calls and its read back."""

    def test_a_tag_object_or_ref_github_does_not_make_stops_the_run(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_TAG_OBJECT_FAIL="1", **self.signed_settings()
        )
        self.assertEqual(status, 46, output)
        self.assertIn("GitHub made no tag object for {}".format(TAG), output)
        self.assertNotIn("/git/refs ", "\n".join(self.calls("gh")))
        os.remove(self.log)
        self.clear_recovery()
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_REF_FAIL="1", **self.signed_settings()
        )
        self.assertEqual(status, 46, output)
        self.assertIn("GitHub made no ref for the tag object", output)
        self.assertEqual(self.tags(self.origin), [])
        self.assertNotIn("release create", "\n".join(self.calls("gh")))

    def test_a_lightweight_tag_read_back_on_the_commit_stops_with_no_release(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_REF_LIGHTWEIGHT="1", **self.signed_settings()
        )
        self.assertEqual(status, 47, output)
        commit = self.git("rev-parse", "HEAD")
        self.assertIn("is a commit naming {}, not an annotated tag".format(commit), output)
        self.assertNotIn("release create", "\n".join(self.calls("gh")))
        self.assertNotIn("gh release create", output)

    def test_the_read_back_retries_a_failure_and_then_names_the_recovery(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_FLAKY_READS="2", **self.signed_settings()
        )
        self.assertEqual(status, 0, output)
        self.assertEqual(self.released(), self.gh_release(*self.assets()))
        self.git("-C", self.origin, "tag", "-d", TAG)
        os.remove(self.origin + ".flaky")
        os.remove(self.log)
        self.clear_recovery()
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_FLAKY_READS="3", **self.signed_settings()
        )
        self.assertEqual(status, 47, output)
        self.assertIn("was made on GitHub and could not be read back", output)
        reads = [line for line in self.calls("gh") if "/git/ref/tags/" in line]
        self.assertEqual(
            len(reads),
            3 + 3,
            "absent before, at the first upload and at the tag; three tries",
        )
        # --verify-tag asks only that a tag of the name exists, so a tag that was not read is never
        # followed by a bare release command: the recovery file's tag check goes before its own.
        self.assertNotIn("gh release create", output)
        self.assertIn(
            "No release made; the recovery file's tag check and the release line after it", output
        )
        self.assertIn("commands that finish this release are in " + self.recovery_file(), output)

    def test_a_declined_or_failed_release_keeps_the_tag_and_names_the_recovery(self) -> None:
        status, output = self.run_release(stdin="\n" * 4, **self.signed_settings())
        self.assertEqual(status, 48, output)
        self.assertIn("no confirmation for the GitHub release {}".format(TAG), output)
        self.assertIn("gh release create {} {}".format(TAG, " ".join(self.assets())), output)
        self.assertEqual(self.tags(self.origin), [TAG])
        self.assertEqual(
            self.calls("gh"),
            self.github_checks() + self.rechecks() + self.tag_creation() + self.tag_checks(),
        )
        self.git("-C", self.origin, "tag", "-d", TAG)
        self.clear_recovery()
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_RELEASE_EXIT="1", **self.signed_settings()
        )
        self.assertEqual(status, 48, output)
        self.assertIn(
            "gh could not create the release {}; the tag is on GitHub, and the release is made "
            "with: (cd {} && gh release create {} {}".format(
                TAG, self.release_path("")[:-1], TAG, " ".join(self.assets())
            ),
            output,
        )
        self.assertEqual(self.tags(self.origin), [TAG])


class FirstUploadAndRecovery(GitHubFixture):
    """The checks after the first upload's Return, and the recovery file written then."""

    def test_an_ancestor_of_main_that_is_not_its_tip_is_released(self) -> None:
        # GitHub's compare of main...<an older commit on main> answers "behind" (checked against
        # the real API: ahead_by 0, behind_by 2), so "behind" and "identical" are what pass.
        built = self.git("rev-parse", "HEAD")
        for message in ("later one", "later two"):
            with open(os.path.join(self.root, "build.sh"), "a") as handle:
                handle.write("# {}\n".format(message))
            self.commit_and_push(message)
        self.git("checkout", "--quiet", "--detach", built)
        status, output = self.run_release(stdin=EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(self.git("-C", self.origin, "rev-parse", TAG + "^{commit}"), built)

    def test_a_declined_later_upload_names_what_is_on_r2_and_the_recovery_file(self) -> None:
        status, output = self.run_release(stdin="\nno\n", **self.signed_settings())
        self.assertEqual(status, 44, output)
        self.assertIn(
            "no confirmation for {}; {} not uploaded; on R2 already: {}; {} has the "
            "commands".format(DMG_OBJECT, DMG_OBJECT, ZIP_OBJECT, self.recovery_file()),
            output,
        )
        self.assertNotIn("nothing uploaded", output)

    def test_a_token_running_out_at_the_first_upload_stops_it(self) -> None:
        self.moves_clock = True
        # Three hours left before the build; at the prompt, the clock moves on to a minute before.
        expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)

        def clock_moves_on(terminal: int) -> None:
            with open(self.origin + ".clock", "w") as handle:
                handle.write(str(3 * 3600 - 60))
            os.write(terminal, b"\n\x04")

        for stdin, prompt, code, uploads in (("", "Return to upload " + ZIP_OBJECT, 43, 0),):
            with self.subTest(code=code):
                status, output = self.release_at_prompt(
                    stdin,
                    prompt,
                    clock_moves_on,
                    FAKE_GH_TOKEN_EXPIRES=expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    **self.signed_settings(),
                )
                self.assertEqual(status, code, output)
                self.assertIn("since gh's token for github.com expires within 300 seconds", output)
                self.assertIn("gh auth login", output)
                self.assertEqual(len(self.calls("wrangler")), uploads, output)
                os.remove(self.origin + ".clock")
                self.clear_recovery()
                os.remove(self.log)

    def test_the_first_upload_asks_github_again_after_its_return(self) -> None:
        # A tag made, or main moved, while the first upload's prompt waits: nothing is uploaded.
        status, output = self.return_after("", "Return to upload releases/", self.tag_on_github)
        self.assertEqual(status, 43, output)
        self.assertIn("nothing uploaded, since GitHub has a tag {} now".format(TAG), output)
        self.assertEqual(self.calls("wrangler"), [])
        self.assertFalse(os.path.exists(self.recovery_file()))
        self.git("-C", self.origin, "tag", "-d", TAG)

        def main_moves() -> None:
            tree = self.git("rev-parse", "HEAD^{tree}")
            other = self.git("-C", self.origin, "commit-tree", tree, "-m", "another history")
            self.git("-C", self.origin, "update-ref", "refs/heads/main", other)

        status, output = self.return_after("", "Return to upload releases/", main_moves)
        self.assertEqual(status, 43, output)
        self.assertIn("no longer shows", output)
        self.assertEqual(self.calls("wrangler"), [])

    def test_a_recovery_file_that_cannot_be_written_whole_stops_with_nothing_uploaded(
        self,
    ) -> None:
        partial = self.recovery_file() + ".partial"

        def partial_is_a_folder() -> None:
            os.makedirs(partial)

        # The write fails: a folder where the file is written.
        status, output = self.return_after("", "Return to upload releases/", partial_is_a_folder)
        self.assertEqual(status, 43, output)
        self.assertIn(
            "nothing uploaded, since {} could not be written".format(self.recovery_file()), output
        )
        self.assertEqual(self.calls("wrangler"), [])
        self.assertFalse(os.path.exists(self.recovery_file()))
        os.rmdir(partial)
        os.remove(self.log)
        # The rename fails: the file written whole is removed, and none is in place.
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_MV_FAIL="recovery.txt.partial", **self.signed_settings()
        )
        self.assertEqual(status, 43, output)
        self.assertIn("nothing uploaded, since", output)
        self.assertEqual(self.calls("wrangler"), [])
        self.assertFalse(os.path.exists(self.recovery_file()))
        self.assertFalse(os.path.exists(partial))

    def test_the_release_names_the_built_commit_as_its_target(self) -> None:
        commit = self.git("rev-parse", "HEAD")
        status, output = self.run_release(stdin="\n" * 8, **self.signed_settings())
        self.assertEqual(status, 52, output)
        release = next(line for line in self.recovery_lines() if "gh release create" in line)
        self.assertIn("--verify-tag --target {} ".format(commit), release)

    def test_the_recovery_file_has_every_command_that_finishes_the_release(self) -> None:
        commit = self.git("rev-parse", "HEAD")
        # Declined at the first upload: nothing uploaded, so no recovery file and no suffix.
        status, output = self.run_release(stdin="", **self.signed_settings())
        self.assertEqual(status, 43, output)
        self.assertFalse(os.path.exists(self.recovery_file()))
        self.assertNotIn("built commit", output)
        # Declined at the feed: every later stop names the built commit and the file.
        status, output = self.run_release(stdin="\n" * 8, **self.signed_settings())
        self.assertEqual(status, 52, output)
        self.assertIn(
            "[built commit {}; the commands that finish this release are in {}".format(
                commit, self.recovery_file()
            ),
            output,
        )
        lines = self.recovery_lines()
        self.assertIn(commit, lines[0])
        self.assertTrue(lines[0].startswith("echo '"), lines[0])
        self.assertEqual([line for line in lines if line.lstrip().startswith("#")], [])
        self.assertEqual(len([line for line in lines if " r2 object put " in line]), 7)
        # Pasted whole into the operator's zsh, with HEAD moved on: the archives again, the tag
        # on the commit the file names, the release, then the copies, the pointer and the feed.
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# a later commit\n")
        self.commit_and_push("a later commit")
        os.remove(self.log)
        pasted = self.paste_into_zsh(lines)
        self.assertNotIn("quote>", pasted)
        self.assertEqual(len(self.calls("wrangler")), 7, pasted)
        self.assertEqual(self.git("-C", self.origin, "cat-file", "-t", TAG), "tag")
        self.assertEqual(self.git("-C", self.origin, "rev-parse", TAG + "^{commit}"), commit)
        self.assertEqual(self.released(), self.gh_release(*self.assets(), commit=commit), pasted)

    def test_a_failed_upload_in_the_recovery_file_stops_the_uploads_after_it(self) -> None:
        status, output = self.run_release(stdin="\n" * 8, **self.signed_settings())
        self.assertEqual(status, 52, output)
        lines = self.recovery_lines()
        os.remove(self.log)
        # The disk image's upload fails: the package, the copies, the pointer and the feed after
        # it never run.
        pasted = self.paste_into_zsh(
            ["export FAKE_WRANGLER_FAIL_ON=" + BUCKET + "/" + DMG_OBJECT] + lines
        )
        uploaded = [line.split(" ")[4] for line in self.calls("wrangler")]
        self.assertEqual(uploaded, [BUCKET + "/" + ZIP_OBJECT, BUCKET + "/" + DMG_OBJECT], pasted)

    def test_a_whole_recovery_file_pasted_with_a_failed_upload_makes_no_tag_or_release(
        self,
    ) -> None:
        # Stopped at the tag's prompt, so the tag and the release are the file's to make.
        status, output = self.run_release(stdin="\n" * 3, **self.signed_settings())
        self.assertEqual(status, 46, output)
        lines = self.recovery_lines()
        os.remove(self.log)
        pasted = self.paste_into_zsh(
            ["export FAKE_WRANGLER_FAIL_ON=" + BUCKET + "/" + DMG_OBJECT] + lines
        )
        made = "\n".join(self.calls("gh"))
        self.assertNotIn("/git/tags ", made, pasted)
        self.assertNotIn("/git/refs ", made, pasted)
        self.assertNotIn("release create", made, pasted)
        self.assertEqual(self.tags(self.origin), [])
        # With the tag already on GitHub, as a 47 leaves it, the release line is skipped too.
        self.tag_on_github()
        self.paste_into_zsh(["export FAKE_WRANGLER_FAIL_ON=" + BUCKET + "/" + DMG_OBJECT] + lines)
        self.assertNotIn("release create", "\n".join(self.calls("gh")))
        self.git("-C", self.origin, "tag", "-d", TAG)
        # Pasted again once the upload works, in the same shell: everything runs.
        os.remove(self.log)
        pasted = self.paste_into_zsh(
            ["export FAKE_WRANGLER_FAIL_ON=" + BUCKET + "/" + DMG_OBJECT]
            + lines
            + ["unset FAKE_WRANGLER_FAIL_ON"]
            + lines[1:]
        )
        self.assertEqual(self.tags(self.origin), [TAG], pasted)
        self.assertEqual(self.released(), self.gh_release(*self.assets()), pasted)

    def test_a_failed_ref_call_is_finished_from_the_recovery_file_as_its_message_says(
        self,
    ) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_REF_FAIL="1", **self.signed_settings()
        )
        self.assertEqual(status, 46, output)
        self.assertIn("docs/releasing.md's row for this exit", output)
        self.assertNotIn("rerun", output)
        lines = self.recovery_lines()
        read = next(index for index, line in enumerate(lines) if "/git/ref/tags/" in line)
        os.remove(self.log)
        # The tag's read answers Not Found, so its two lines; then the release's three.
        pasted = self.paste_into_zsh(lines[read : read + 6])
        self.assertIn("(HTTP 404)", pasted)
        self.assertEqual(self.git("-C", self.origin, "cat-file", "-t", TAG), "tag")
        self.assertEqual(
            self.git("-C", self.origin, "rev-parse", TAG + "^{commit}"),
            self.git("rev-parse", "HEAD"),
        )
        self.assertEqual(self.released(), self.gh_release(*self.assets()), pasted)

    def test_the_recovery_release_line_refuses_a_tag_that_is_not_annotated_on_the_commit(
        self,
    ) -> None:
        status, output = self.run_release(stdin="\n" * 3, **self.signed_settings())
        self.assertEqual(status, 46, output)
        lines = self.recovery_lines()
        # The tag check and the release.
        made = next(index for index, line in enumerate(lines) if "gh release create" in line)
        release = lines[made - 1 : made + 1]
        # Lightweight, on the very commit: --verify-tag alone would release it.
        self.git("-C", self.origin, "tag", TAG, self.git("rev-parse", "HEAD"))
        os.remove(self.log)
        pasted = self.paste_into_zsh(release)
        self.assertIn("STOP: the tag {} on GitHub is not an annotated tag".format(TAG), pasted)
        self.assertNotIn("release create", "\n".join(self.calls("gh")))
        # Annotated on the commit, as the file's tag lines make it: released.
        self.git("-C", self.origin, "tag", "-d", TAG)
        self.tag_on_github()
        pasted = self.paste_into_zsh(release)
        self.assertEqual(self.released(), self.gh_release(*self.assets()), pasted)

    def test_no_run_empties_build_release_while_a_recovery_file_is_there(self) -> None:
        status, output = self.run_release(stdin="\n" * 4, **self.signed_settings())
        self.assertEqual(status, 48, output)
        # A release with this build number is refused before this, by its tag on GitHub.
        for arguments in (("--dry-run",), ("--local",)):
            with self.subTest(arguments=arguments):
                status, output = self.run_release(
                    *arguments, stdin=EVERY_RETURN, **self.signed_settings()
                )
                self.assertEqual(status, 12, output)
                self.assertIn("rm " + self.recovery_file(), output)
                self.assertTrue(os.path.isfile(self.release_path(RELEASE_NAME + ".zip")))
        self.clear_recovery()
        status, output = self.run_release("--dry-run")
        self.assertEqual(status, 0, output)


class GitHubToken(GitHubFixture):
    """The token gh hands over, its scopes, and gh's stderr."""

    def test_a_token_without_repo_scope_is_refused_and_a_fine_grained_one_is_not(self) -> None:
        for scopes in ("gist, read:org, workflow", "", "repo_deployment"):
            with self.subTest(scopes=scopes):
                status, output = self.run_release(FAKE_GH_SCOPES=scopes, **self.signed_settings())
                self.assertEqual(status, 7, output)
                self.assertIn("neither the repo nor the public_repo scope", output)
                self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        for scopes in ("public_repo", "delete_repo, gist, read:org, repo, workflow", "none"):
            with self.subTest(scopes=scopes):
                status, output = self.run_release("--dry-run", FAKE_GH_SCOPES=scopes)
                self.assertEqual(status, 0, output)
                self.assertNotIn("exit 7:", output)

    def test_github_failing_to_say_what_the_token_may_do_is_not_called_a_missing_scope(
        self,
    ) -> None:
        status, output = self.run_release(FAKE_GH_HEADERS_FAIL="1", **self.signed_settings())
        self.assertEqual(status, 7, output)
        self.assertIn("gh could not ask GitHub what its token", output)
        self.assertIn("(HTTP 503)", output)
        self.assertNotIn("gh auth refresh", output)

    def test_a_token_about_to_expire_at_the_tag_or_the_release_stops_that_step(self) -> None:
        self.moves_clock = True
        # Three hours left before the build; at the prompt, the clock moves on to a minute before.
        expires = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=3)

        def clock_moves_on(terminal: int) -> None:
            with open(self.origin + ".clock", "w") as handle:
                handle.write(str(3 * 3600 - 60))
            os.write(terminal, b"\n\x04")

        for stdin, prompt, code, said in (
            ("\n" * 3, "Return to make the tag", 46, "no tag made"),
            ("\n" * 4, "Return to create the GitHub release", 48, "no release made"),
        ):
            with self.subTest(code=code):
                status, output = self.release_at_prompt(
                    stdin,
                    prompt,
                    clock_moves_on,
                    FAKE_GH_TOKEN_EXPIRES=expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    **self.signed_settings(),
                )
                self.assertEqual(status, code, output)
                self.assertIn(said + ", since gh's token for github.com expires within", output)
                self.assertIn("gh auth login", output)
                self.assertNotIn("release create", "\n".join(self.calls("gh")))
                os.remove(self.origin + ".clock")
                self.clear_recovery()
                if code == 46:
                    self.assertNotIn("/git/tags ", "\n".join(self.calls("gh")))
                os.remove(self.log)

    def test_a_token_from_the_environment_has_no_expiry_to_check_and_says_so(self) -> None:
        soon = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10)
        status, output = self.run_release(
            "--dry-run",
            GH_TOKEN="fixture-token",
            FAKE_GH_TOKEN_EXPIRES=soon.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        self.assertEqual(status, 0, output)
        self.assertEqual(output.count("gh cannot say when that token expires"), 1, output)
        self.assertNotIn("--json hosts", "\n".join(self.calls("gh")))

    def test_a_token_that_expires_within_two_hours_is_refused(self) -> None:
        now = datetime.datetime.now(datetime.timezone.utc)
        soon = (now + datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        status, output = self.run_release(FAKE_GH_TOKEN_EXPIRES=soon, **self.signed_settings())
        self.assertEqual(status, 7, output)
        self.assertIn("expires in", output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))
        later = (now + datetime.timedelta(hours=3)).isoformat()
        status, output = self.run_release("--dry-run", FAKE_GH_TOKEN_EXPIRES=later)
        self.assertEqual(status, 0, output)
        self.assertNotIn("exit 7:", output)

    def test_a_token_in_the_environment_is_used_by_gh_alone_and_no_keychain_read(self) -> None:
        for name in ("GH_TOKEN", "GITHUB_TOKEN"):
            with self.subTest(name=name):
                status, output = self.run_release(
                    stdin=EVERY_RETURN,
                    **{name: "fixture-token", "GH_ENTERPRISE_TOKEN": "enterprise"},
                    **self.signed_settings(),
                )
                self.assertEqual(status, 0, output)
                self.assertIn("gh uses the token in {} from the environment".format(name), output)
                self.assertNotIn("--show-token", "\n".join(self.calls("gh")))
                self.assertEqual(self.built_with()["GH_TOKEN"], "unset")
                self.assertEqual(self.built_with()["GITHUB_TOKEN"], "unset")
                with open(self.log) as handle:
                    self.assertNotIn("leaked", handle.read())
                self.clear_recovery()
                self.git("-C", self.origin, "tag", "-d", TAG)
                os.remove(self.origin + ".release")
                os.remove(self.log)

    def test_the_token_reaches_gh_alone(self) -> None:
        status, output = self.run_release(stdin=EVERY_RETURN, **self.signed_settings())
        self.assertEqual(status, 0, output)
        self.assertEqual(self.built_with()["GH_TOKEN"], "unset")
        with open(self.log) as handle:
            self.assertNotIn("leaked GH_TOKEN", handle.read())

    def test_a_warning_gh_prints_never_becomes_part_of_an_answer(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_WARN="1", **self.signed_settings()
        )
        self.assertEqual(status, 0, output)
        self.assertIn("gh: a warning on stderr", output)

    def test_the_read_back_retries_a_404_right_after_the_tag_is_made(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN,
            FAKE_GH_FLAKY_READS="2",
            FAKE_GH_FLAKY_404="1",
            **self.signed_settings(),
        )
        self.assertEqual(status, 0, output)


class ReleaseStep(GitHubFixture):
    """The GitHub release's own step: its archives, Ctrl-C, a moved tag."""

    def test_an_archive_missing_when_the_release_is_made_stops_it(self) -> None:
        def dmg_goes() -> None:
            os.remove(self.release_path(RELEASE_NAME + ".dmg"))

        status, output = self.return_after(
            "\n" * 4, "Return to create the GitHub release", dmg_goes
        )
        self.assertEqual(status, 48, output)
        self.assertIn(RELEASE_NAME + ".dmg, one of its archives, is missing", output)
        self.assertNotIn("release create", "\n".join(self.calls("gh")))

    def test_ctrl_c_while_github_is_asked_stops_with_the_steps_code_and_line(self) -> None:
        status, output = self.interrupt_release(
            "\n" * 4, "fake gh: waiting in tags", FAKE_GH_SLOW="tags", **self.signed_settings()
        )
        self.assertEqual(status, 46, output)
        self.assertIn(
            "FATAL (exit 46): interrupted while the tag {} was being made".format(TAG), output
        )
        self.clear_recovery()
        os.remove(self.log)
        status, output = self.interrupt_release(
            "\n" * 5,
            "fake gh: waiting in release",
            FAKE_GH_SLOW="release",
            **self.signed_settings(),
        )
        self.assertEqual(status, 48, output)
        self.assertIn("FATAL (exit 48): interrupted while gh release create ran", output)
        self.assertIn("gh release view {} --repo github.com/{}".format(TAG, GITHUB_REPO), output)

    def test_a_404_reading_the_tag_after_the_release_is_retried_not_called_moved(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_404_AFTER_RELEASE="1", **self.signed_settings()
        )
        self.assertEqual(status, 0, output)
        self.assertNotIn("gh release delete", output)
        self.assertFalse(os.path.exists(self.recovery_file()))
        after = self.calls("gh")[self.calls("gh").index(self.released()) :]
        self.assertEqual(len([call for call in after if "/git/ref/tags/" in call]), 2, after)

    def test_a_recovery_file_that_cannot_be_removed_after_the_release_is_named(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_RM_FAIL="recovery.txt", **self.signed_settings()
        )
        self.assertEqual(status, 52, output)
        self.assertIn(
            "the release {} is finished, and {} could not be removed".format(
                TAG, self.recovery_file()
            ),
            output,
        )

    def test_a_release_whose_tag_cannot_be_read_after_is_not_called_moved(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_READS_FAIL_AFTER_RELEASE="1", **self.signed_settings()
        )
        self.assertEqual(status, 48, output)
        self.assertIn(
            "GitHub could not be asked whether it is published and its tag unchanged", output
        )
        self.assertIn("(HTTP 503)", output)
        self.assertNotIn("gh release delete", output)
        self.assertTrue(os.path.exists(self.recovery_file()), "the recovery file is kept")
        after = self.calls("gh")[self.calls("gh").index(self.released()) :]
        self.assertEqual(len([call for call in after if "/git/ref/tags/" in call]), 3, after)

    def test_a_release_left_a_draft_is_reported_and_its_recovery_line_finishes_it(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_RELEASE_DRAFT="1", **self.signed_settings()
        )
        self.assertEqual(status, 48, output)
        self.assertIn("the release {} is a draft".format(TAG), output)
        self.assertIn("--clobber", output)
        self.assertTrue(os.path.exists(self.recovery_file()), "the recovery file is kept")
        lines = self.recovery_lines()
        made = next(index for index, line in enumerate(lines) if "gh release create" in line)
        self.assertIn("/build/release && gh release create", lines[made])
        finish = lines[made + 1]
        os.remove(self.log)
        # The view line says it is a draft; the line after the release finishes it.
        pasted = self.paste_into_zsh([lines[made - 2], finish])
        self.assertIn('"isDraft": true', pasted)
        calls = self.calls("gh")
        self.assertIn(
            "gh release upload {} {} --repo github.com/{} --clobber".format(
                TAG, " ".join(self.assets()), GITHUB_REPO
            ),
            calls,
            pasted,
        )
        self.assertEqual(
            calls[-1],
            "gh release edit {} --repo github.com/{} --draft=false".format(TAG, GITHUB_REPO),
        )
        with open(self.origin + ".release") as handle:
            self.assertEqual(handle.read().strip(), "false")
        # On a published release that line does nothing.
        os.remove(self.log)
        self.paste_into_zsh([finish])
        self.assertNotIn("release upload", "\n".join(self.calls("gh")))

    def test_ctrl_c_between_a_steps_return_and_its_operation_stops_with_its_code(self) -> None:
        for stdin, prompt, code in (
            ("", "Return to upload " + ZIP_OBJECT, 43),
            ("\n" * 3, "Return to make the tag", 46),
        ):
            with self.subTest(code=code):
                status, output = self.interrupt_after_return(stdin, prompt, "compare")
                self.assertEqual(status, code, output)
                self.assertIn(
                    "FATAL (exit {}): interrupted after Return, before ".format(code), output
                )
                self.assertNotIn("no confirmation", output)
                for name in (".armed", ".waiting"):
                    os.remove(self.origin + name)
                if os.path.exists(self.recovery_file()):
                    self.clear_recovery()
        status, output = self.interrupt_after_return(
            "\n" * 4, "Return to create the GitHub release", "readback"
        )
        self.assertEqual(status, 48, output)
        self.assertIn(
            "FATAL (exit 48): interrupted after Return, before the GitHub release {}".format(TAG),
            output,
        )
        self.assertNotIn("release create", "\n".join(self.calls("gh")))

    def test_ctrl_c_while_the_tag_is_read_back_stops_with_47(self) -> None:
        status, output = self.interrupt_release(
            "\n" * 4,
            "fake gh: waiting in readback",
            FAKE_GH_SLOW="readback",
            **self.signed_settings(),
        )
        self.assertEqual(status, 47, output)
        self.assertIn(
            "FATAL (exit 47): interrupted while the tag {} was read back".format(TAG), output
        )
        self.assertIn("built commit", output)

    def test_a_release_published_without_an_archive_stops_with_the_upload(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_RELEASE_DROPS_ASSET="1", **self.signed_settings()
        )
        self.assertEqual(status, 48, output)
        self.assertIn(
            "the release {} is published without {}.pkg. Attach the archives with".format(
                TAG, RELEASE_NAME
            ),
            output,
        )
        self.assertIn("gh release upload {} {}".format(TAG, " ".join(self.assets())), output)
        self.assertIn("--clobber", output)
        self.assertTrue(os.path.exists(self.recovery_file()), "the recovery file is kept")

    def test_a_traced_run_never_writes_the_token(self) -> None:
        # bash -x, as an operator debugging a run with | tee would; the token from gh auth status,
        # then from the environment, appears nowhere in what the run writes.
        for settings in ({}, {"GH_TOKEN": "fixture-token"}):
            with self.subTest(environment=sorted(settings)):
                finished = subprocess.run(
                    [BASH, "-x", os.path.join(self.root, "tools", "release.sh")],
                    cwd=self.root,
                    env=self.environment({**settings, **self.signed_settings()}),
                    input=EVERY_RETURN,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=120,
                )
                output = finished.stdout + finished.stderr
                self.assertEqual(finished.returncode, 0, output[-3000:])
                self.assertIn("+ gh_with_token", output, "the run was traced")
                self.assertNotIn("fixture-token", output)
                self.clear_recovery()
                self.git("-C", self.origin, "tag", "-d", TAG)
                for name in (".release", ".release.assets"):
                    os.remove(self.origin + name)

    def test_ctrl_c_while_the_recovery_file_is_removed_stops_with_52(self) -> None:
        # The feed's upload ends the release, and its code covers the recovery file's removal.
        status, output = self.interrupt_release(
            EVERY_RETURN, "fake rm: waiting", FAKE_RM_SLOW="recovery.txt", **self.signed_settings()
        )
        self.assertEqual(status, 52, output)
        self.assertIn(
            "FATAL (exit 52): interrupted while the recovery file was removed; the release is "
            "finished",
            output,
        )

    def test_a_release_made_while_its_tag_moved_is_reported_with_the_deletions(self) -> None:
        status, output = self.run_release(
            stdin=EVERY_RETURN, FAKE_GH_RELEASE_MOVES_TAG="1", **self.signed_settings()
        )
        self.assertEqual(status, 48, output)
        self.assertIn(
            "the release {} was made, and the tag on GitHub is no longer".format(TAG), output
        )
        self.assertIn(
            "gh release delete {} --repo github.com/{} --yes".format(TAG, GITHUB_REPO), output
        )
        self.assertTrue(os.path.exists(self.recovery_file()), "the recovery file is kept")

    def test_a_lightweight_tag_on_the_commit_is_not_this_releases_tag(self) -> None:
        def lightweight() -> None:
            self.git("-C", self.origin, "tag", "-f", TAG, self.git("rev-parse", "HEAD"))

        status, output = self.return_after(
            "\n" * 4, "Return to create the GitHub release", lightweight
        )
        self.assertEqual(status, 48, output)
        self.assertIn(
            "is a commit naming {}, not an annotated tag".format(self.git("rev-parse", "HEAD")),
            output,
        )
        self.assertIn("-X DELETE repos/{}/git/refs/tags/{}".format(GITHUB_REPO, TAG), output)
        self.assertNotIn("release create", "\n".join(self.calls("gh")))

    def test_a_tag_deleted_or_unreadable_while_the_release_waits_says_which(self) -> None:
        def tag_goes() -> None:
            self.git("-C", self.origin, "tag", "-d", TAG)

        status, output = self.return_after(
            "\n" * 4, "Return to create the GitHub release", tag_goes
        )
        self.assertEqual(status, 48, output)
        self.assertIn(
            "since the tag {} is gone from GitHub; make it with the recovery".format(TAG), output
        )
        self.assertNotIn("-X DELETE", output)
        self.clear_recovery()
        os.remove(self.log)

        def github_fails() -> None:
            with open(self.origin + ".reads-fail", "w"):
                pass

        status, output = self.return_after(
            "\n" * 4, "Return to create the GitHub release", github_fails
        )
        self.assertEqual(status, 48, output)
        self.assertIn("could not be read (gh: Service Unavailable (HTTP 503))", output)
        self.assertNotIn("-X DELETE", output)

    def test_a_tag_moved_while_the_release_waits_stops_before_the_release(self) -> None:
        def tag_moves() -> None:
            tree = self.git("rev-parse", "HEAD^{tree}")
            other = self.git("-C", self.origin, "commit-tree", tree, "-m", "another commit")
            self.git("-C", self.origin, "tag", "-f", TAG, other)

        status, output = self.return_after(
            "\n" * 4, "Return to create the GitHub release", tag_moves
        )
        self.assertEqual(status, 48, output)
        self.assertIn("is a commit naming", output)
        self.assertIn("then make it with the recovery file's two tag lines", output)
        self.assertNotIn("release create", "\n".join(self.calls("gh")))


class Local(ReleaseFixture):
    """--local: a signed, notarized and stapled build and its archives, and nothing published."""

    def test_local_builds_signed_and_publishes_nothing(self) -> None:
        # No CHANGELOG section, no origin/main, no gh and no wrangler are needed, and a dirty
        # tree is built, marked -mod.
        with open(os.path.join(self.root, "build.sh"), "a") as handle:
            handle.write("# an uncommitted change\n")
        os.remove(os.path.join(self.fakes, "gh"))
        status, output = self.run_release(
            "--local",
            stdin=EVERY_RETURN,
            BUILD_VERSION="20261225.0100",
            WRANGLER=os.path.join(self.directory, "no-wrangler"),
            **self.signed_settings(),
        )
        self.assertEqual(status, 0, output)
        name = "Downtimer-0.1.0-20261225.0100"
        self.assertTrue(os.path.isfile(self.release_path(name + ".zip")))
        self.assertTrue(os.path.isfile(self.release_path(name + ".dmg")))
        self.assertTrue(os.path.isfile(self.release_path(name + ".pkg")))
        self.assertIn("local build finished " + name, output)
        submitted = [line for line in self.calls("xcrun") if " submit " in line]
        self.assertEqual(len(submitted), 3, "the app, the dmg and the pkg are notarized")
        self.assertEqual(self.calls("wrangler"), [])
        self.assertEqual(self.calls("gh"), [])
        self.assertEqual(self.calls("curl"), [], "the live feed is not read")
        self.assertEqual(
            [line for line in self.calls("git") if " tag" in line or " push" in line], []
        )
        self.assertEqual(self.tags(), [])
        self.assertFalse(os.path.exists(self.release_path("index.xml")))

    def test_local_still_needs_the_signing_settings(self) -> None:
        settings = self.signed_settings()
        del settings["NOTARY_PROFILE"]
        status, output = self.run_release("--local", **settings)
        self.assertEqual(status, 4, output)
        self.assertFalse(os.path.exists(os.path.join(self.root, "build-env.txt")))


class TheExitCodesClimb(unittest.TestCase):
    def test_release_sh_exits_ascend_and_match_the_readme(self) -> None:
        with open(os.path.join(REPO_ROOT, "tools", "release.sh")) as handle:
            script = handle.read()
        ladder = [
            (name, int(code)) for name, code in re.findall(r"^(EXIT_[A-Z_]+)=(\d+)$", script, re.M)
        ]
        codes = [code for name, code in ladder if name != "EXIT_USAGE"]
        self.assertEqual(codes, list(range(1, len(codes) + 1)), "release.sh's ladder has a gap")
        # Every exit goes through a named code, so the ladder above is every exit there is.
        self.assertEqual(re.findall(r"^[^#\n]*\bexit [1-9]\d*\b", script, re.M), [])
        # Each code's first use, in file order, is the order the codes are declared in.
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
            r"`tools/release\.sh` exits:\n\n\| Code \| Meaning \|\n\| --- \| --- \|\n((?:\|.*\n)+)",
            readme,
        )
        self.assertIsNotNone(table, "docs/build-and-delivery.md's release.sh exit table moved")
        assert table is not None
        documented = [int(row) for row in re.findall(r"^\| (\d+) \|", table.group(1), re.M)]
        self.assertEqual(documented, codes)
        # The rows say what the script runs and says, so a row cannot outlive a changed message.
        rows = dict(re.findall(r"^\| (\d+) \| (.*) \|$", table.group(1), re.M))
        wording: Dict[int, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
            7: (
                ("--json hosts --show-token", "--no-refresh", "gh --version", "7200 seconds"),
                ("gh auth token",),
            ),
            10: (("temporary file", "200 or 404", "not an appcast", "item of this build"), ()),
            9: (
                ("recovery.txt", "curl -q -sI", "never a release command"),
                ("the message has the",),
            ),
            43: (("main", "a tag of the name", "after its Return", "recovery file"), ()),
            46: (
                ("main", "a tag of the name", "after Return", "no tag object or no ref", "Ctrl-C"),
                ("gh release create",),
            ),
            47: (
                ("three tries", "recovery file's tag check", "never a bare `gh release create`"),
                ("the message has the recovery", "command above"),
            ),
            48: (
                ("tag stays on GitHub", "Ctrl-C", "a draft"),
                ("the message has the `gh release create` command",),
            ),
            52: (("index.xml", "recovery file could not be removed", "Ctrl-C"), ()),
        }
        for code, (required, forbidden) in wording.items():
            with self.subTest(row=code):
                for phrase in required:
                    self.assertIn(phrase, rows[str(code)])
                for phrase in forbidden:
                    self.assertNotIn(phrase, rows[str(code)])
        for phrase in ("auth status --active --no-refresh --hostname", "--json hosts --show-token"):
            self.assertIn(phrase, script, "row 7 names a call the script makes")
        # The release steps cite no code by number: the table above is the one place they are,
        # so a renumbering cannot leave a step naming the old code.
        steps = readme[readme.index("1. **Arguments.**") : table.start()]
        self.assertEqual(re.findall(r"stops? (?:the run|it) at \d+", steps), [])
        # The pipeline chart's numbers are the ladder: each code once, and every code there is.
        with open(os.path.join(REPO_ROOT, "docs", "auto-update.md")) as handle:
            guide = handle.read()
        chart = guide[guide.index("## The release pipeline") :]
        chart = chart[: chart.index("```", chart.index("```mermaid") + 3)]
        # A code's place is the chart text since the code before it on its line or the line break
        # (<br/>) before it, whichever is later, so each code is cited beside its own step's words.
        # The note's range (7 to 11 ...) restates codes and is not a place.
        chart = re.sub(r"\(\d+ to \d+[^)]*\)", "", chart)
        places: Dict[int, List[str]] = {}
        reading_order: List[int] = []
        for line in chart.splitlines():
            start = 0
            # Whole numbers that are codes, so 1.0, R2, 200 and 404 are text, not codes.
            for number in re.finditer(r"(?<![\w.])(\d+)(?![\w.])", line):
                code = int(number.group(1))
                if code not in codes:
                    continue
                place = line[start : number.start()].rsplit("<br/>", 1)[-1]
                places.setdefault(code, []).append(place)
                reading_order.append(code)
                start = number.end()
        self.assertEqual(sorted(places), codes, "the chart cites each code, and only codes")
        # The first appearance of each code, in reading order.
        first_seen = [
            code for index, code in enumerate(reading_order) if code not in reading_order[:index]
        ]
        self.assertEqual(first_seen, codes, "the chart meets the codes in the order a run does")
        # Each code's steps; every place a code is cited must name one of them.
        step_phrases: Dict[int, Tuple[str, ...]] = {
            1: ("outside the checkout",),
            2: ("wrangler config",),
            3: ("ignored file",),
            4: ("setting missing",),
            5: ("no wrangler",),
            6: ("YYYYMMDD.HHMM",),
            7: ("push access",),
            8: ("main lacks HEAD",),
            9: ("tag on GitHub",),
            10: ("already on the update host",),
            11: ("CHANGELOG.md",),
            12: ("build/release.lock",),
            13: ("key",),
            14: ("build.sh failed",),
            15: ("tree unchanged",),
            16: ("ditto -c -k --keepParent",),
            17: ("notarytool submit",),
            18: ("status Accepted",),
            19: ("stapler staple",),
            20: ("stapler validate",),
            21: ("--type execute",),
            22: ("version-build.zip",),
            23: ("hdiutil create",),
            24: ("hdiutil verify",),
            25: ("codesign",),
            26: ("notarytool submit",),
            27: ("status Accepted",),
            28: ("stapler staple",),
            29: ("stapler validate",),
            30: ("--type open",),
            31: ("pkgbuild", "productbuild", "Distribution"),
            32: ("productsign",),
            33: ("notarytool submit",),
            34: ("status Accepted",),
            35: ("stapler staple",),
            36: ("stapler validate",),
            37: ("--type install",),
            38: ("R2: curl",),
            39: ("404 empty",),
            40: ("anything else",),
            41: ("--feed index.xml",),
            42: ("latest.json",),
            43: ("tag absent", " zip "),
            44: (" dmg ",),
            45: (" pkg ",),
            46: ("tag absent", "POST git/"),
            47: ("three tries: an annotated tag",),
            48: ("archives are there", "gh release create", "not a draft"),
            49: (" Downtimer.dmg ",),
            50: (" Downtimer.pkg ",),
            51: (" latest.json ",),
            52: (" index.xml ",),
        }
        self.assertEqual(sorted(step_phrases), codes)
        for code, phrases in step_phrases.items():
            for place in places[code]:
                with self.subTest(code=code, place=place):
                    self.assertTrue(any(phrase in place for phrase in phrases))


class TheThriftNoticesShip(unittest.TestCase):
    """Apache-2.0 asks for its license and NOTICE in any copy, and the wheel carries neither."""

    def test_the_license_and_notice_are_in_the_tree_and_copied_into_the_bundle(self) -> None:
        folder = os.path.join(REPO_ROOT, "third-party", "thrift")
        with open(os.path.join(folder, "LICENSE")) as handle:
            self.assertIn("Apache License\n                           Version 2.0", handle.read())
        with open(os.path.join(folder, "NOTICE")) as handle:
            self.assertTrue(handle.read().startswith("Apache Thrift\n"))
        with open(os.path.join(REPO_ROOT, "build.sh")) as handle:
            build = handle.read()
        self.assertIn(
            'THIRD_PARTY_THRIFT="${APP_BUNDLE}/Contents/Resources/third-party/thrift"', build
        )
        self.assertIn(
            'cp "${REPO_ROOT}/third-party/thrift/LICENSE" "${REPO_ROOT}/third-party/thrift/NOTICE" '
            '"${THIRD_PARTY_THRIFT}/"',
            build,
        )

    def test_the_pinned_thrift_is_the_version_the_notices_came_from(self) -> None:
        with open(os.path.join(REPO_ROOT, "vendor-requirements.txt")) as handle:
            self.assertRegex(handle.read(), r"(?m)^thrift==0\.24\.0\b")


class TheBuildSealsTheFeed(unittest.TestCase):
    """build.sh's UPDATE_FEED_URL: refused unless https, before anything is built."""

    def setUp(self) -> None:
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="build-feed-test."))
        self.addCleanup(shutil.rmtree, self.directory)
        # build.sh alone: past the feed check it finds no tools/source_fingerprint.py and stops at
        # the fingerprint's own exit, so a broken check cannot start a real build.
        shutil.copy2(os.path.join(REPO_ROOT, "build.sh"), self.directory)
        self.fakes = os.path.join(self.directory, "fakes")
        write_executable(os.path.join(self.fakes, "git"), "#!/bin/bash\nexit 97\n")

    def build(self, feed: str) -> Tuple[int, str]:
        finished = subprocess.run(
            [BASH, os.path.join(self.directory, "build.sh"), "--no-relaunch"],
            cwd=self.directory,
            env={
                "PATH": self.fakes + ":/usr/bin:/bin",
                "HOME": self.directory,
                "INSTALL_DIR": "",
                "UPDATE_FEED_URL": feed,
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return finished.returncode, finished.stdout + finished.stderr

    def test_anything_but_an_https_url_is_refused_before_the_build(self) -> None:
        for feed in (
            "http://upd8s.example.com/index.xml",
            "upd8s.example.com/index.xml",
            "https:///index.xml",
            "https://upd8s.example.com/a b.xml",
            "https://upd8s.example.com/index.xml?a=1&b=2",
            "https://upd8s.example.com/<index>.xml",
        ):
            with self.subTest(feed=feed):
                status, output = self.build(feed)
                self.assertEqual(status, 3, output)
                self.assertIn("UPDATE_FEED_URL must be an https URL", output)
                self.assertFalse(os.path.exists(os.path.join(self.directory, "build")))

    def test_an_https_url_or_none_passes_the_check(self) -> None:
        for feed in ("", "https://upd8s.example.com/index.xml", "https://example.com:8443/f/i.xml"):
            with self.subTest(feed=feed):
                status, output = self.build(feed)
                self.assertEqual(status, 4, output)
                self.assertIn("could not fingerprint the sources", output)

    def test_the_main_info_plist_seals_it_beside_the_public_key(self) -> None:
        with open(os.path.join(REPO_ROOT, "build.sh")) as handle:
            build = handle.read()
        main_plist = re.findall(r"<<PLIST\n(.*?)\nPLIST\n", build, re.S)[0]
        self.assertRegex(
            main_plist,
            r"<key>DowntimerUpdatePublicEDKey</key>\s*<string>\$\{UPDATE_PUBLIC_KEY\}</string>\s*"
            r"<key>DowntimerUpdateFeedURL</key>\s*<string>\$\{UPDATE_FEED_URL\}</string>",
        )
        self.assertIn('UPDATE_FEED_URL="${UPDATE_FEED_URL:-}"', build)


class TheFeedFile(unittest.TestCase):
    def test_the_feed_is_index_xml_and_written_under_build_by_default(self) -> None:
        self.assertEqual(release_feed.FEED_FILE_NAME, "index.xml")
        self.assertEqual(release_feed.DEFAULT_FEED, os.path.join(REPO_ROOT, "build", "index.xml"))


if __name__ == "__main__":
    unittest.main()
