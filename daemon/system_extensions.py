"""System extensions, read from `/Library/SystemExtensions/db.plist`, not `systemextensionsctl`.

The database is world-readable (mode 644) and names each extension's identifier, team, state,
categories, the bundle it was activated from (`originPath`) and the app holding it (`container`,
the string `$null` once that app is gone). Reading it spawns nothing and asks for no access.

Removing one is not a file operation. Apple documents two ways (*Installing System Extensions and
Drivers*, developer.apple.com/documentation/systemextensions): the system uninstalls an app's
extensions when the app is deleted, and the app itself can submit a deactivation request. The
third, `systemextensionsctl uninstall <team> <id>`, is not in the tool's man page on macOS 27.4,
and the tool's own binary carries the refusal "this tool cannot be used if System Integrity
Protection is enabled", so it is handed over only when `csrutil status` says SIP is disabled.
"""

import os
import plistlib
from typing import Any, Callable, List, Mapping, Sequence, Tuple, TypedDict

import dtcommon
from resolution_model import shell_argument, shell_command

# Typed as `str` so a test points it at a fixture.
DB_PATH: str = "/Library/SystemExtensions/db.plist"
CSRUTIL: str = "/usr/bin/csrutil"
CSRUTIL_TIMEOUT = 10
SYSTEMEXTENSIONSCTL = "systemextensionsctl"
# The `container` an extension whose app is gone has, as NSKeyedArchiver writes nil.
NO_CONTAINER = "$null"
# States from `systemextensionsctl(8)`, as db.plist spells them. Only an activated one is
# installed: `terminated_waiting_for_uninstall_on_reboot` is already on its way out.
INSTALLED_PREFIX = "activated"
# Words for each category, for a note a person reads.
CATEGORY_WORDS = {
    "com.apple.system_extension.network_extension": "network extension",
    "com.apple.system_extension.endpoint_security": "Endpoint Security extension",
    "com.apple.system_extension.cmio": "camera extension",
    "com.apple.system_extension.driver_extension": "driver extension",
}
SIP_DISABLED = "disabled"
SIP_ENABLED = "enabled"
SIP_UNKNOWN = "unknown"

Runner = Callable[[List[str], int], Tuple[int, str, str]]


class Extension(TypedDict):
    """One installed system extension, as db.plist records it."""

    identifier: str
    team: str
    state: str
    categories: List[str]
    # The app holding it: the container's bundle path, or the `.app` its origin path is in; ""
    # when neither names one.
    app: str
    origin: str
    # Where macOS keeps its copy, `/Library/SystemExtensions/<uuid>/<id>.systemextension`.
    staged: str


def read(path: str = "") -> Tuple[List[Extension], str]:
    """(every installed extension, why the database did not read, "" when it did)."""
    try:
        with open(path or DB_PATH, "rb") as handle:
            database = plistlib.load(handle)
    except FileNotFoundError:
        return [], ""  # no extension was ever activated: measured, not unknown
    except dtcommon.PLIST_READ_ERRORS as read_error:
        return [], "{} did not read ({})".format(path or DB_PATH, type(read_error).__name__)
    entries = database.get("extensions") if isinstance(database, dict) else None
    if not isinstance(entries, list):
        return [], "{} has no extensions list".format(path or DB_PATH)
    found: List[Extension] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        state = str(entry.get("state", ""))
        if not state.startswith(INSTALLED_PREFIX):
            continue
        origin = str(entry.get("originPath", ""))
        found.append(
            {
                "identifier": str(entry.get("identifier", "")),
                "team": str(entry.get("teamID", "")),
                "state": state,
                # A list comprehension over the categories, as strings.
                "categories": [str(each) for each in entry.get("categories") or []],
                "app": container_app(entry.get("container"), origin),
                "origin": origin,
                "staged": staged_path(entry.get("stagedBundleURL")),
            }
        )
    return found, ""


def container_app(container: Any, origin: str) -> str:
    """The app that holds the extension: the container's bundle path, else the `.app` in its
    origin path. A `$null` container still has an origin, which names the app that is gone."""
    if isinstance(container, dict) and container.get("bundlePath"):
        return str(container["bundlePath"])
    marker = origin.find(".app/")
    return origin[: marker + len(".app")] if marker >= 0 else ""


def staged_path(url: Any) -> str:
    relative = str(url.get("relative", "")) if isinstance(url, dict) else ""
    return relative[len("file://") :].rstrip("/") if relative.startswith("file://") else ""


def for_app(extensions: Sequence[Extension], app_path: str) -> List[Extension]:
    """The extensions `app_path` holds, by its container or its origin path."""
    normal = os.path.normpath(app_path)
    # A list comprehension over the extensions whose app is this bundle.
    return [
        extension
        for extension in extensions
        if extension["app"] and os.path.normpath(extension["app"]) == normal
    ]


def kind_words(extension: Mapping[str, Any]) -> str:
    # A generator over the categories' words, the first known one taken.
    return next(
        (
            CATEGORY_WORDS[each]
            for each in extension.get("categories") or []
            if each in CATEGORY_WORDS
        ),
        "system extension",
    )


def describe(extension: Mapping[str, Any]) -> str:
    """`camera extension com.example.Camera (team ABCDE12345, activated_enabled)`."""
    return "{} {} (team {}, {})".format(
        kind_words(extension),
        extension.get("identifier"),
        extension.get("team") or "unknown",
        extension.get("state"),
    )


def sip_state(runner: Runner) -> str:
    """`disabled`, `enabled` or `unknown`, from `csrutil status`, which only reads."""
    try:
        code, stdout, _ = runner([CSRUTIL, "status"], CSRUTIL_TIMEOUT)
    except OSError:
        return SIP_UNKNOWN
    if code != 0:
        return SIP_UNKNOWN
    line = stdout.strip().splitlines()[0] if stdout.strip() else ""
    if line.endswith("status: disabled."):
        return SIP_DISABLED
    if line.endswith("status: enabled."):
        return SIP_ENABLED
    return SIP_UNKNOWN  # a custom configuration, or wording this does not know


def uninstall_command(extension: Mapping[str, Any]) -> str:
    """`systemextensionsctl uninstall <team> <id>`, each value quoted."""
    return shell_command(
        SYSTEMEXTENSIONSCTL + " uninstall",
        shell_argument(str(extension.get("team", ""))),
        shell_argument(str(extension.get("identifier", ""))),
    )


def removal_words(sip: str) -> str:
    """Why there is or is not an uninstall command, for a note."""
    if sip == SIP_DISABLED:
        return (
            "`systemextensionsctl uninstall` is handed over because System Integrity Protection "
            "is disabled here; it refuses to run while SIP is enabled"
        )
    return (
        "no command removes it here: `systemextensionsctl uninstall` refuses to run while System "
        "Integrity Protection is enabled, which it {}".format(
            "is" if sip == SIP_ENABLED else "may be (csrutil status did not say)"
        )
    )
