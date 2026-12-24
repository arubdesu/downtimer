"""Who already patches an app, read from its signing authority.

Light 3 asks whether autopkg covers the software on disk. For a good deal of /Applications that
is the wrong question, and asking it produces gaps nobody can close: Apple ships Safari, the App
Store updates Keynote, munki delivers Zoom, and an in-house build has no upstream recipe to find
because there is no upstream. Each of those is somebody's job - just never autopkg's.

The signing authority says which, and says it per machine rather than from a list of app names
somebody has to keep current:

  Apple-signed *and* SIP-protected       Apple, bundled with the OS       -> light 1
  Apple Mac OS Application Signing       Mac App Store                    -> light 1
  Apple iPhone OS Application Signing    an iPad app on Apple Silicon     -> light 1
  Developer ID, in an in-house team      built here                       -> no upstream
  ad-hoc or unsigned                     built here, unsigned             -> no upstream
  Developer ID, anyone else              genuinely autopkg's problem

A Chromium browser's web-app shim is decided before any of that, from its Info.plist rather than
its signature: `app_mode_loader` as the executable and a browser's `CrBundleIdentifier`. It is
ad hoc signed, so the table would file it in-house, and it is the browser's.

`Contents/_MASReceipt/receipt` is read as well, because it is the more direct evidence of a store
*install* where an app has both. The two agree on everything seen so far; the receipt is what
catches a store app whose signature has been re-stapled.

Apple signing alone is deliberately **not** enough to call something OS-bundled, and getting this
wrong is the expensive mistake in this module. Apple signs everything it ships, including
standalone developer downloads that receive no automatic updates whatsoever: on the machine this
was written against, `Xcode` and `SF Symbols` are both Apple-signed, both manually downloaded,
and neither is patched by anything. Excusing them as OS components would have hidden a 174-day-old
unpatched Xcode. So `apple_bundled` additionally requires the `SF_RESTRICTED` BSD flag - System
Integrity Protection - which is what actually distinguishes a file installed and owned by macOS
from one a person put in /Applications. `Safari` has it; `Xcode` does not, and falls through
to the ordinary recipe pipeline where it belongs.

Read by a bundled Swift helper, `downtimer-provenance`, over the Security framework. This used to
be two osquery queries - `signature` for the authority and team, `file` for the BSD flags - and
the move collapsed them into one in-process pass. Measured over 47 apps: **105 ms against roughly
500 ms**, and it removes the only reason this module needed an osquery session at all.

The helper takes newline-delimited paths on stdin and returns one JSON row per bundle, keeping the
snake_case field names the osquery table used so this side's parsing did not change shape. A
bundle that cannot be read has an `error` on its own row rather than failing the batch,
because one unreadable app must not cost the other forty-six.

Two alternatives were measured and rejected.

`codesign -dvv` is one process per bundle, and 0.6s for Xcode alone.

`santactl fileinfo` batches and returns richer data - Santa's own rule decision, the quarantine
download agent, the signing ID - but takes **9.6 seconds** for the same 47 apps, because reaching
a rule decision means hashing every binary. That is inherent to its job rather than a flaw in it.
Its rule state and download provenance are genuinely additive, and neither osquery nor the
Security framework offers them, but they answer a different question: *would this be allowed to
run*, not *who keeps it current*. That belongs on a path a human triggers for one app, not in a
sweep that runs on a schedule. Adding it here would have made light 3 an order of magnitude
slower to answer a question it never asked.

Nothing here is a *trust* decision. An authority is being read to route a reporting question, not
to decide whether code should run - Santa and the pins in dependencies.py do that, with real
verification, which is exactly why this can afford not to. A wrong answer here means an app is
reported in the wrong bucket.
"""

import json
import os
import plistlib
from typing import Any, Dict, List, Set, Tuple, TypedDict

import dtcommon

# The leaf authority Apple uses for each delivery channel. Matched exactly: a substring test on
# "Apple" would sweep in every Developer ID certificate, which chains to Apple by design.
# Apple signs with two distinct identities and the difference decides who patches the app.
# `macOS Software Signing` is reserved for macOS system software, so it settles the question by
# itself — including for a beta seed app like Feedback Assistant, which installs to
# /Applications/Utilities with no SIP flag and is still Apple's to update. `Software Signing` is
# the general Apple identity and also covers hand-downloaded developer tools that nothing
# patches, Xcode among them, so it needs the SIP flag as corroboration before it means the OS.
APPLE_SYSTEM_AUTHORITY = "macOS Software Signing"
APPLE_GENERAL_AUTHORITY = "Software Signing"
APPLE_OS_AUTHORITIES = (APPLE_GENERAL_AUTHORITY, APPLE_SYSTEM_AUTHORITY)
APP_STORE_AUTHORITIES = ("Apple Mac OS Application Signing", "Apple iPhone OS Application Signing")
PROVENANCE_APPLE = "apple_bundled"
PROVENANCE_MAC_APP_STORE = "mac_app_store"
PROVENANCE_IN_HOUSE = "in_house"
# A Chromium browser's web-app shim: a stub bundle the browser writes for an installed web app
# (`~/Applications/Chrome Apps.localized` for Chrome), whose executable is the browser's own
# `app_mode_loader` and whose content is served by the browser. It is ad hoc signed with no team,
# which is exactly what the in-house rule reads, so it is decided before any signature is.
PROVENANCE_BROWSER_WEB_APP = "browser_web_app"
WEB_APP_LOADER = "app_mode_loader"
# `CrBundleIdentifier` values that make a bundle a shim, matched exactly. Each is added when a
# shim from that browser is measured: an unmeasured browser's shim stays in the pipeline, which is
# the direction that shows something rather than hides it.
CHROMIUM_BROWSER_IDS = ("com.google.Chrome",)
# Everything else: a third-party Developer ID app, which is exactly what autopkg is for.
PROVENANCE_THIRD_PARTY = ""
# Contents/Helpers, reached from Contents/Resources/daemon — two levels up, not one. The single
# `..` this used to have resolved to Contents/Resources/Helpers, which does not exist, so the
# packaged app silently ran with provenance off while every dev run found the build path below
# and looked fine. Losing provenance does not fail the light; it makes every store, Apple and
# munki-managed app fall through to the recipe pipeline, which reported twelve apps as having
# "no recipe in the org" when the truth was that nobody had asked who patches them.
HELPER_BUNDLE_SUBPATH = "../../Helpers/downtimer-provenance"
HELPER_BUILD_SUBPATH = "../app/.build/release/downtimer-provenance"
HELPER_TIMEOUT = 120


class ProvenanceIndex(TypedDict):
    """Signing authority and team per app path, plus what counts as in-house here."""

    available: bool
    reason: str
    authorities: Dict[str, str]
    teams: Dict[str, str]
    restricted: Set[str]
    # Apple's own binaries, by the platform identifier rather than by an authority string.
    platform: Set[str]
    # Signed with no identity at all, which is a local build rather than an unreadable one.
    adhoc: Set[str]
    # Bundles the helper could not read. Distinct from unsigned, which it reads perfectly well
    # and reports as having no authority: one is an absence of signature, the other an absence
    # of knowledge, and only the first says anything about who owns the app.
    unreadable_paths: Set[str]
    receipts: Set[str]
    in_house_teams: Set[str]
    unreadable: List[str]
    # Path -> the updater the bundle includes ("sparkle", "squirrel"), and path -> its declared
    # `SUFeedURL`. Absent for a bundle with neither, and empty when an older helper did not say.
    updaters: Dict[str, str]
    sparkle_feeds: Dict[str, str]
    # Path -> the main executable's architectures from `Bundle.executableArchitectures`. Absent
    # where the helper read none or predates the field: unknown, never "no arm64 slice".
    architectures: Dict[str, List[str]]
    # Bundles declaring LSRequiresNativeExecution, which Launch Services never runs translated.
    requires_native: Set[str]
    # Path -> the browser's bundle identifier, for each Chromium web-app shim (`web_app_browser`).
    # Read from Info.plist rather than by the helper, so it is answered with the helper absent.
    web_apps: Dict[str, str]


def load_provenance(config: Dict[str, Any], app_paths: List[str]) -> ProvenanceIndex:
    """One helper call for every installed app; unavailable leaves all but shims third-party."""
    autopkg_config = config.get("autopkg", {})
    configured_teams = autopkg_config.get("in_house_team_ids", [])
    index: ProvenanceIndex = {
        "available": False,
        "reason": "",
        "authorities": {},
        "teams": {},
        "restricted": set(),
        # Reported by the helper and kept rather than discarded: Apple's own binaries have a
        # platform identifier and no team, and an ad-hoc signature has neither a team nor an
        # authority. Without both, those two and "the signature could not be read" are one
        # indistinguishable state - which is how an unreadable bundle came to be filed as
        # something this operator built.
        "platform": set(),
        "adhoc": set(),
        "unreadable_paths": set(),
        "receipts": set(),
        "in_house_teams": {str(team) for team in configured_teams if team},
        "unreadable": [],
        "updaters": {},
        "sparkle_feeds": {},
        "architectures": {},
        "requires_native": set(),
        "web_apps": {},
    }
    for app_path in app_paths:
        browser = web_app_browser(app_path)
        if browser:
            index["web_apps"][app_path] = browser
    if not app_paths:
        index["reason"] = "no installed apps to ask about"
        return index

    helper = resolve_helper(config)
    if not helper:
        index["reason"] = "downtimer-provenance helper not found beside the daemon"
        return index

    rows, error = run_helper(helper, app_paths)
    if error:
        index["reason"] = error
        return index
    for row in rows:
        path = str(row.get("path") or "")
        if not path:
            continue
        if row.get("error"):
            # Recorded rather than dropped: an app whose signature cannot be read is a fact worth
            # reporting, and it must not silently become "third-party, so autopkg's problem".
            index["unreadable"].append("{}: {}".format(os.path.basename(path), row["error"]))
            index["unreadable_paths"].add(path)
        index["authorities"][path] = str(row.get("authority") or "")
        index["teams"][path] = str(row.get("team_identifier") or "")
        if row.get("restricted"):
            index["restricted"].add(path)
        if row.get("platform_binary"):
            index["platform"].add(path)
        if row.get("adhoc"):
            index["adhoc"].add(path)
        if row.get("mas_receipt"):
            index["receipts"].add(path)
        if row.get("updater"):
            index["updaters"][path] = str(row["updater"])
        if row.get("sparkle_feed_url"):
            index["sparkle_feeds"][path] = str(row["sparkle_feed_url"])
        if isinstance(row.get("architectures"), list):
            index["architectures"][path] = [str(name) for name in row["architectures"]]
        if row.get("requires_native"):
            index["requires_native"].add(path)
    index["available"] = True
    return index


def web_app_browser(app_path: str) -> str:
    """The browser whose web-app shim this bundle is, or "" when it is not one or will not read.

    Recognized by the bundle's own fields, never by the folder it sits in: the executable is the
    browser's `app_mode_loader` and `CrBundleIdentifier` names a browser in CHROMIUM_BROWSER_IDS.
    Both are required, because `CFBundleIdentifier`'s `com.google.Chrome.app.` prefix is a naming
    habit and a loader alone does not say whose it is.
    """
    info_plist = os.path.join(app_path, "Contents", "Info.plist")
    try:
        with open(info_plist, "rb") as plist_handle:
            contents = plistlib.load(plist_handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    if not isinstance(contents, dict):
        return ""
    browser = str(contents.get("CrBundleIdentifier") or "")
    if contents.get("CFBundleExecutable") != WEB_APP_LOADER:
        return ""
    return browser if browser in CHROMIUM_BROWSER_IDS else ""


def resolve_helper(config: Dict[str, Any]) -> str:
    """Preference first, then beside the daemon in the bundle, then the local build."""
    override = str(config.get("tool_paths", {}).get("provenance_helper", ""))
    if override:
        expanded = os.path.expanduser(override)
        return expanded if os.access(expanded, os.X_OK) else ""
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (HELPER_BUNDLE_SUBPATH, HELPER_BUILD_SUBPATH):
        resolved = os.path.normpath(os.path.join(here, candidate))
        if os.access(resolved, os.X_OK):
            return resolved
    return ""


def run_helper(helper: str, app_paths: List[str]) -> Tuple[List[Dict[str, Any]], str]:
    """(rows, error). Paths go over stdin: argv has a length limit and a quoting problem."""
    code, stdout, stderr = dtcommon.run(
        [helper], timeout=HELPER_TIMEOUT, stdin_text="\n".join(app_paths) + "\n"
    )
    if code != 0:
        return [], "provenance helper failed: {}".format((stderr or stdout).strip()[:160])
    try:
        parsed = json.loads(stdout or "[]")
    except ValueError as parse_error:
        return [], "provenance helper returned unparseable json: {}".format(parse_error)
    if not isinstance(parsed, list):
        return [], "expected a list of rows, got {}".format(type(parsed).__name__)
    return [row for row in parsed if isinstance(row, dict)], ""


def classify(
    index: ProvenanceIndex, app_path: str, bundle_id: str, extra_store_ids: Set[str]
) -> str:
    """Who patches this app, or PROVENANCE_THIRD_PARTY when the answer is "nobody but autopkg".

    Pure: every fact it needs was gathered by the helper, so nothing here touches the disk.
    """
    # Ahead of every signature question, and of the helper being available: a shim is ad hoc
    # signed, so asked later it is filed in-house, and its owner is the browser either way.
    if app_path in index["web_apps"]:
        return PROVENANCE_BROWSER_WEB_APP
    if bundle_id in extra_store_ids:
        return PROVENANCE_MAC_APP_STORE
    if not index["available"] or app_path not in index["authorities"]:
        return PROVENANCE_THIRD_PARTY
    if app_path in index["receipts"]:
        return PROVENANCE_MAC_APP_STORE
    authority = index["authorities"][app_path]
    # The platform identifier before the authority string: Apple's own binaries have no team
    # at all, and this is the flag `codesign` prints as `Platform identifier=` rather than a
    # name that could be reworded between releases.
    if app_path in index["platform"]:
        return PROVENANCE_APPLE
    if authority == APPLE_SYSTEM_AUTHORITY:
        return PROVENANCE_APPLE
    if authority == APPLE_GENERAL_AUTHORITY and app_path in index["restricted"]:
        return PROVENANCE_APPLE
    if authority in APP_STORE_AUTHORITIES:
        return PROVENANCE_MAC_APP_STORE
    if index["teams"].get(app_path, "") in index["in_house_teams"]:
        return PROVENANCE_IN_HOUSE
    if app_path in index["unreadable_paths"]:
        # The signature could not be read, which says nothing about who owns the app. This used
        # to land in-house along with everything else with no authority, so a bundle nobody
        # could read was filed as something this operator's own team builds - wrong, and the
        # most reassuring possible way to be wrong. No ownership is asserted here; the helper's
        # error is already reported in `unreadable` and reaches the light's details.
        return PROVENANCE_THIRD_PARTY
    if not authority or app_path in index["adhoc"]:
        # Ad-hoc and unsigned both land here, and both are read rather than assumed: the helper
        # reports an ad-hoc signature as such, and an unsigned bundle as one it read fine with
        # no authority at all. Either way nothing upstream publishes a recipe for it.
        return PROVENANCE_IN_HOUSE
    return PROVENANCE_THIRD_PARTY


def describe(index: ProvenanceIndex) -> str:
    """One line for the light's details, naming the source rather than just a count."""
    if not index["available"]:
        return (
            "  provenance: OFF ({}) - store, Apple and munki-managed apps cannot be "
            "separated out, so recipe findings below are overstated".format(
                index["reason"] or "no reason recorded"
            )
        )
    unsigned = sum(1 for authority in index["authorities"].values() if not authority)
    unreadable = ", {} unreadable".format(len(index["unreadable"])) if index["unreadable"] else ""
    return (
        "  provenance: {} via downtimer-provenance, {} SIP-protected, {} unsigned{}, {}: {}".format(
            dtcommon.counted(len(index["authorities"]), "signature"),
            len(index["restricted"]),
            unsigned,
            unreadable,
            dtcommon.plural_form(len(index["in_house_teams"]), "in-house team"),
            ", ".join(sorted(index["in_house_teams"])) or "none",
        )
    )
