#!/usr/local/bin/managed_python3
"""Print the window number of a Tart VM's window, for `screencapture -l`.

tools/clean_mac_vm.sh shot runs this under MacAdmins Python, whose PyObjC has Quartz. The window
is the one whose owner is Tart, whose title is the VM's name and whose layer is 0, the normal
window layer. macOS leaves out other apps' window titles until the terminal app has Screen
Recording permission, so Tart windows with no title say that permission is missing.

Exits 1 when no window matches, 2 when Quartz cannot be imported.
"""

import sys
from typing import Any, List, Mapping, Optional, Sequence

TART_OWNER = "Tart"
NORMAL_LAYER = 0


def main(arguments: Sequence[str]) -> int:
    if len(arguments) != 1:
        print("usage: vm_window.py <VM name>", file=sys.stderr)
        return 1
    vm_name = arguments[0]
    try:
        import Quartz  # ty: ignore[import-not-found]
    except ImportError as error:
        print(
            "Quartz could not be imported ({}); run with MacAdmins Python".format(error),
            file=sys.stderr,
        )
        return 2
    windows = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID,
    )
    window_number = pick_window(list(windows or []), vm_name)
    if window_number is not None:
        print(window_number)
        return 0
    print(why_not_found(list(windows or []), vm_name), file=sys.stderr)
    return 1


def pick_window(windows: List[Mapping[str, Any]], vm_name: str) -> Optional[int]:
    """The first, so front-most, normal-layer Tart window titled with the VM's name."""
    for window in windows:
        if (
            window.get("kCGWindowOwnerName") == TART_OWNER
            and window.get("kCGWindowName") == vm_name
            and window.get("kCGWindowLayer") == NORMAL_LAYER
        ):
            return int(window["kCGWindowNumber"])
    return None


def why_not_found(windows: List[Mapping[str, Any]], vm_name: str) -> str:
    # Tart's normal-layer windows, whatever their titles.
    tart_windows = [
        window
        for window in windows
        if window.get("kCGWindowOwnerName") == TART_OWNER
        and window.get("kCGWindowLayer") == NORMAL_LAYER
    ]
    if not tart_windows:
        return "no Tart window is on screen; {} runs without --no-graphics to have one".format(
            vm_name
        )
    if all(not window.get("kCGWindowName") for window in tart_windows):
        return (
            "Tart's windows have no titles, so the terminal app lacks Screen Recording permission"
            " in System Settings > Privacy & Security > Screen & System Audio Recording"
        )
    return "no Tart window is titled {}".format(vm_name)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
