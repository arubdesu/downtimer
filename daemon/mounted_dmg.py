#!/usr/bin/env managed_python3
"""A disk image's version, read by attaching it: opt-in, `AutopkgMountDiskImagesForVersions`.

The last reader `checks_autopkg.read_offer` asks, and only for a `.dmg` no other source answered
(decision *A disk image is mounted to read its version only when the operator turns it on*).
The cached image is attached read-only, unbrowsed and unverified at a fresh temporary mount
point, the bundle whose identifier is the installed copy's is read from its Info.plist, and the
image is detached in a `finally`, forced when a plain detach fails. Every way this can fail is a
reason on the row, never a light failure: rule 1, because nothing the operator can run makes a
mount succeed, and rule 2, because a version nobody read is unknown.

One gate per run serializes the mounts and closes after a failure that would repeat: a stalled
or refused attach, a volume macOS would not let this process read, or an image left mounted.
Every image after that is not attached this run and says why, so an antivirus stall costs one
timeout per run rather than one per image, and nothing is retried.
"""

import os
import plistlib
import re
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import check_costs
import download_versions
import dtcommon

HDIUTIL = "/usr/bin/hdiutil"
# Measured 0.2 to 0.5s per attach and 0.35s per detach on 2026-12-08, 6 MB to 496 MB with
# `-noverify`; 30s is for scanning software that holds a new volume open, not for the image.
ATTACH_TIMEOUT = 30
DETACH_TIMEOUT = 30
# (short version, build, why neither was read): what `version_in_mounted_image` answers.
MountedVersion = Tuple[str, str, str]
Runner = Callable[[List[str], int], Tuple[int, str, str]]
# The notice macOS 27's hdiutil prints on every call; `checks_autopkg.HDIUTIL_DEPRECATION` too.
DEPRECATION = re.compile(r"hdiutil: WARNING: '[^']*' is deprecated")
# What hdiutil prints, matched in lower case, for the refusals this names. Any other failure is
# quoted as hdiutil said it, because guessing at its cause would state something unmeasured.
REFUSED_TEXT = ("operation not permitted", "permission denied", "not authorized")
UNRECOGNIZED_TEXT = ("image not recognized", "no mountable file systems", "corrupt image")
TIMED_OUT = (
    "the mount did not finish in {}s, which scanning software that inspects disk images can "
    "cause".format(ATTACH_TIMEOUT)
)
REFUSED = "the mount was refused ({}), by macOS or by security software on this Mac"
DENIED = (
    "macOS denied access to the mounted volume ({}); the Removable Volumes privacy setting may "
    "decide it"
)


def new_gate() -> Dict[str, Any]:
    """The run's gate: a lock that serializes mounts, and why mounting stopped ("" while open)."""
    return {"lock": threading.Lock(), "stopped": ""}


def version_in_mounted_image(
    path: str,
    bundle_id: str,
    gate: Dict[str, Any],
    runner: Optional[Runner] = None,
    cost: Optional[check_costs.CheckCost] = None,
) -> MountedVersion:
    """The bundle's versions inside the image at `path`, matched by `bundle_id`.

    `runner` defaults to `dtcommon.run` with an empty stdin, looked up at the call so a test
    scripting `dtcommon.run` answers hdiutil too; the empty stdin is EOF, which declines a
    license an image asks to have accepted rather than waiting on it. `cost` is the calling
    recipe check's `check_costs` record: the seconds waited for the lock and the seconds spent
    holding it are added to it separately, so a check queued behind another's mount is told apart
    from one whose own mount was slow.
    """
    stand_in = download_versions.stand_in_reason(path)
    if stand_in:
        # Never attached: the prune's stand-in has the image's size and none of its bytes.
        return "", "", stand_in
    run = runner or (lambda argv, timeout: dtcommon.run(argv, timeout, stdin_text=""))
    name = os.path.basename(path)
    asked = time.monotonic()
    with gate["lock"]:
        waited = time.monotonic() - asked
        if gate["stopped"]:
            check_costs.note_mount(cost, waited, None)
            return (
                "",
                "",
                "{} was not mounted, because {} earlier this run".format(name, gate["stopped"]),
            )
        started = time.monotonic()
        short, build, why, stop = attach_and_read(path, bundle_id, run)
        if stop:
            gate["stopped"] = stop
        mounted = time.monotonic() - started
        check_costs.note_mount(cost, waited, mounted)
        dtcommon.log(
            "autopkg: mounted {} in {:.1f}s after {:.1f}s waiting for the mount lock -> {}".format(
                name, mounted, waited, why or "{} ({})".format(short, build)
            )
        )
        return short, build, why


def attach_and_read(path: str, bundle_id: str, run: Runner) -> Tuple[str, str, str, str]:
    """(short, build, why not, why later images are not mounted); the image is always detached."""
    mount_point = tempfile.mkdtemp(prefix="downtimer-dmg-")
    attached = False
    short = build = why = stop = ""
    try:
        argv = [HDIUTIL, "attach", "-readonly", "-nobrowse", "-noautoopen", "-noverify"]
        argv += ["-plist", "-mountpoint", mount_point, path]
        code, stdout, stderr = run(argv, ATTACH_TIMEOUT)
        attached = code == 0
        why, repeats = attach_failure(code, stderr)
        stop = why if repeats else ""
        if attached:
            why = mounted_at(stdout, mount_point)
        if attached and not why:
            short, build, why, denied = read_bundle(mount_point, bundle_id)
            stop = stop or denied
    finally:
        left = detach(mount_point, run) if attached or os.path.ismount(mount_point) else ""
        if left:
            stop = left
            dtcommon.log("autopkg: {}".format(left))
        if not os.path.ismount(mount_point):
            try:
                os.rmdir(mount_point)
            except OSError:
                pass
    return short, build, why, stop


def failure_text(stderr: str) -> str:
    """hdiutil's `… failed …` line, else its last line that is not macOS 27's deprecation notice.

    The notice (`hdiutil: WARNING: 'attach' is deprecated. …`) is printed on every call, exit 0
    or not, so it is never the error.
    """
    # A comprehension: stderr's non-empty lines, the deprecation notice left out.
    lines = [
        line.strip()
        for line in stderr.splitlines()
        if line.strip() and not DEPRECATION.search(line)
    ]
    failed = [line for line in lines if " failed" in line]
    return (failed or lines or [""])[-1]


def attach_failure(code: int, stderr: str) -> Tuple[str, bool]:
    """(why an attach failed, "" for none; whether the next image would fail the same way).

    A stall and a refusal are about this Mac, so they repeat; an unreadable image is about itself.
    """
    if code == 0:
        return "", False
    if code == 124:
        return TIMED_OUT, True
    text = failure_text(stderr) or "exit {}".format(code)
    lowered = text.lower()
    if any(marker in lowered for marker in REFUSED_TEXT):
        return REFUSED.format(text), True
    if any(marker in lowered for marker in UNRECOGNIZED_TEXT):
        return "hdiutil could not read the image ({})".format(text), False
    return "hdiutil attach failed ({})".format(text), False


def mounted_at(stdout: str, mount_point: str) -> str:
    """ "" when hdiutil's plist reports a volume at `mount_point`, else why the image contains none.

    `-plist` is the output hdiutil promises to machines; a deprecation notice goes to stderr.
    """
    start, end = stdout.find("<?xml"), stdout.rfind("</plist>")
    document = stdout[start : end + len("</plist>")].encode()
    try:
        report = plistlib.loads(document)
    except dtcommon.PLIST_READ_ERRORS:
        return "hdiutil attached the image and its report did not read"
    entities = report.get("system-entities", []) if isinstance(report, dict) else []
    # A comprehension: the mount points hdiutil reports, resolved, since /var is /private/var.
    points = [
        os.path.realpath(str(entity["mount-point"]))
        for entity in entities
        if isinstance(entity, dict) and entity.get("mount-point")
    ]
    if os.path.realpath(mount_point) not in points:
        return "the image attached with no volume at the requested mount point"
    return ""


def read_bundle(mount_point: str, bundle_id: str) -> Tuple[str, str, str, str]:
    """(short, build, why not, why later images are not mounted) for the app at the volume's top.

    Matched by identifier, as a zip's bundle is, so a helper beside the app cannot answer for it.
    A read refused for permission stops the run's mounts: the next volume would be refused too.
    """
    try:
        names = sorted(os.listdir(mount_point))
    except PermissionError as denied:
        reason = DENIED.format(type(denied).__name__)
        return "", "", reason, reason
    except OSError as list_error:
        return "", "", "the mounted volume did not list ({})".format(type(list_error).__name__), ""
    bundles: List[Dict[str, Any]] = []
    for name in names:
        if not name.endswith(".app"):
            continue
        info_plist = os.path.join(mount_point, name, "Contents", "Info.plist")
        try:
            with open(info_plist, "rb") as handle:
                info = plistlib.load(handle)
        except PermissionError as denied:
            reason = DENIED.format(type(denied).__name__)
            return "", "", reason, reason
        except dtcommon.PLIST_READ_ERRORS:
            continue
        if not isinstance(info, dict):
            continue
        if not bundle_id or info.get("CFBundleIdentifier") == bundle_id:
            bundles.append(info)
    if len(bundles) != 1:
        held = "the mounted image contains {} identified as {}".format(
            dtcommon.counted(len(bundles), "bundle"), bundle_id or "anything"
        )
        return "", "", held, ""
    return (
        str(bundles[0].get("CFBundleShortVersionString", "") or ""),
        str(bundles[0].get("CFBundleVersion", "") or ""),
        "",
        "",
    )


def detach(mount_point: str, run: Runner) -> str:
    """Detach, then force it when that fails; "" once it is gone, else what is left mounted."""
    code, _, stderr = run([HDIUTIL, "detach", mount_point], DETACH_TIMEOUT)
    if code == 0:
        return ""
    code, _, forced_stderr = run([HDIUTIL, "detach", "-force", mount_point], DETACH_TIMEOUT)
    if code == 0:
        dtcommon.log(
            "autopkg: detached {} only by force ({})".format(mount_point, failure_text(stderr))
        )
        return ""
    return "an image stayed mounted at {} after a forced detach ({})".format(
        mount_point, failure_text(forced_stderr) or "exit {}".format(code)
    )
