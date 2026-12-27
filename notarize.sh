#!/bin/bash
# Notarize and staple an already-signed package. Signs nothing itself: the app is signed by
# build.sh and the package by munkipkg, and this is the step after both.
#
# The credential never lives in this repo, or in an environment variable, or in this file. It
# lives in the keychain, put there once by the operator:
#
#     xcrun notarytool store-credentials downtimer \
#         --apple-id <appleid> --team-id <team> --password <app-specific-password>
#
# and everything here refers to it by profile name only. The password is an *app-specific* one,
# not the Apple Account password, which does not work here - account.apple.com, Sign-In and
# Security, App-Specific Passwords. notarytool also accepts an App Store Connect API key, which
# is the better choice for anything automated because it is scoped and revocable on its own.
# docs/build-and-delivery.md, "Notarizing and stapling", carries both procedures and the Apple links.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_INFO="${REPO_ROOT}/packaging/build-info.plist"
# Read from build-info.plist rather than repeated here. build.sh and build-info.plist already
# have to agree on the version and the docs audit holds them equal; a third copy would be a
# third thing to drift, and the failure it produces is "no package at <path>" for a package
# that exists under a neighboring name.
APP_VERSION="$(/usr/bin/plutil -extract version raw -o - "${BUILD_INFO}" 2>/dev/null || echo "")"
PACKAGE="${1:-${REPO_ROOT}/packaging/build/downtimer-arm64-${APP_VERSION}.pkg}"
STAGED_APP="${REPO_ROOT}/packaging/payload/Applications/Downtimer.app"
# The keychain profile name, not a secret. Named rather than defaulted to "downtimer" silently,
# because a profile that does not exist produces an authentication error rather than a missing
# one, and that reads as a password problem.
NOTARY_PROFILE="${NOTARY_PROFILE:-}"

stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# Exit codes ascend in the order they can first be reached, matching build.sh and the daemon.
if [ ! -f "${PACKAGE}" ]; then
    echo "FATAL: no package at ${PACKAGE}; run ./build.sh then munkipkg packaging" >&2
    exit 1
fi
if [ -z "${NOTARY_PROFILE}" ]; then
    cat >&2 <<USAGE
FATAL: NOTARY_PROFILE is unset, so there is no credential to submit with.

Create one once, interactively, and it is stored in your keychain:

    xcrun notarytool store-credentials downtimer \\
        --apple-id <appleid> --team-id 4H5SXJ6NRT --password <app-specific-password>

The password is an app-specific one, not your Apple Account password: sign in at
account.apple.com, then Sign-In and Security > App-Specific Passwords > Generate.
It is shown once. See https://support.apple.com/102654

then:

    NOTARY_PROFILE=downtimer ./notarize.sh
USAGE
    exit 2
fi

# Both preflights exist to fail before a network round trip, because the service's answer to
# either of these is a rejection that takes minutes and reads as a notarization problem rather
# than as a signing one.
#
# An unsigned package is rejected outright. `pkgutil --check-signature` is the read that says so.
echo "$(stamp) checking the package signature"
if ! /usr/sbin/pkgutil --check-signature "${PACKAGE}" | grep -q "Developer ID Installer"; then
    echo "FATAL: ${PACKAGE} is not signed by a Developer ID Installer certificate." >&2
    echo "       Set signing_info.identity in packaging/build-info.plist, then rebuild it." >&2
    exit 3
fi
# A package whose *app* is ad-hoc or has no hardened runtime is also rejected, and that failure
# is the confusing one: the package signature is valid and the rejection names the app. Checked
# against the staged payload, which is the tree munkipkg packaged.
if [ -d "${STAGED_APP}" ]; then
    app_signature="$(codesign --display --verbose=2 "${STAGED_APP}" 2>&1 || true)"
    if ! grep -q "^Authority=Developer ID Application" <<<"${app_signature}"; then
        echo "FATAL: ${STAGED_APP} is not signed with a Developer ID Application identity." >&2
        echo "       SIGNING_IDENTITY=\"Developer ID Application: …\" ./build.sh" >&2
        exit 4
    fi
    if ! grep -q "flags=.*runtime" <<<"${app_signature}"; then
        echo "FATAL: ${STAGED_APP} was signed without the hardened runtime." >&2
        echo "       build.sh passes --options runtime; this bundle predates that." >&2
        exit 5
    fi
fi

# --wait rather than polling: notarytool holds the connection and returns the terminal status,
# so there is no interval to choose and no partial state to interpret.
echo "$(stamp) submitting $(basename "${PACKAGE}") as profile ${NOTARY_PROFILE}"
submission="$(mktemp)"
trap 'rm -f "${submission}"' EXIT
if ! xcrun notarytool submit "${PACKAGE}" \
        --keychain-profile "${NOTARY_PROFILE}" --wait --output-format json >"${submission}"; then
    echo "FATAL: the submission itself failed; the response follows" >&2
    cat "${submission}" >&2
    exit 6
fi
# Read with plutil rather than grep or sed: --output-format json is the promised machine
# format, and a status parsed out of prose is the defect this repo keeps finding elsewhere.
status="$(/usr/bin/plutil -extract status raw -o - "${submission}")"
identifier="$(/usr/bin/plutil -extract id raw -o - "${submission}")"
echo "$(stamp) submission ${identifier}: ${status}"
if [ "${status}" != "Accepted" ]; then
    # The log is the only thing that says *which* binary was rejected and why, and it is
    # retrievable only by submission id - so fetch it here rather than leaving that to whoever
    # reads the failure.
    echo "FATAL: not accepted; the service's reasons follow" >&2
    xcrun notarytool log "${identifier}" --keychain-profile "${NOTARY_PROFILE}" >&2 || true
    exit 7
fi

# Stapling writes the ticket into the package, so an offline install verifies without asking
# Apple. Without it a machine with no route to the notarization service treats the package as
# unnotarized, which is the deployment this exists for.
echo "$(stamp) stapling the ticket"
if ! xcrun stapler staple "${PACKAGE}"; then
    echo "FATAL: stapling failed; the package is notarized but not self-sufficient" >&2
    exit 8
fi
# Verified rather than assumed, for the same reason build.sh verifies its own signature: a
# ticket that was written and cannot be read back covers nothing.
if ! xcrun stapler validate "${PACKAGE}"; then
    echo "FATAL: the stapled ticket does not validate" >&2
    exit 9
fi
# What an installing machine will decide, asked locally. `--type install` is the package
# assessment; the default type would answer about an executable and pass a package it rejects.
echo "$(stamp) Gatekeeper's own answer:"
spctl --assess --verbose=2 --type install "${PACKAGE}" 2>&1 || {
    echo "FATAL: Gatekeeper refuses the package this machine just stapled" >&2
    exit 10
}

echo "$(stamp) notarized and stapled ${PACKAGE}"
cat <<NOTES

The ticket is inside the package now, so this file is what ships. Two things worth knowing:

  - Stapling covers the package, not the app inside it. The app is covered because it was
    notarized as part of this submission; a copy of the app extracted from the package and
    distributed on its own would need its own ticket.
  - Re-signing or rebuilding invalidates the ticket. Notarize the package you intend to ship,
    and ship that exact file.
NOTES
