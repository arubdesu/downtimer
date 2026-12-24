"""The git the suite spawns, resolved once per test process.

`/usr/bin/git` is the xcrun shim: every call first looks up the active developer directory and
then execs the git inside it, so it costs about twice what the binary does (median 29.9ms against
14.9ms over 30 runs, 2026-10-22), and the suite spawns git thousands of times. Fixtures and the
daemon calls under test run the binary the shim would have run. Whenever xcrun cannot name an
executable file - missing, failing, stuck past the timeout - the shim is the answer, which is
exactly what every test used before.
"""

import os
import subprocess

SHIM = "/usr/bin/git"
XCRUN = "/usr/bin/xcrun"
# The lookup takes ~30ms. A stuck xcrun costs this much once and then falls back to the shim.
XCRUN_TIMEOUT_SECONDS = 10


def resolve_git() -> str:
    """`xcrun -f git` when it names an executable file, else the shim."""
    try:
        lookup = subprocess.run(
            [XCRUN, "-f", "git"],
            capture_output=True,
            text=True,
            check=False,
            timeout=XCRUN_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return SHIM
    found = lookup.stdout.strip()
    if lookup.returncode == 0 and os.path.isfile(found) and os.access(found, os.X_OK):
        return found
    return SHIM


# Module level, so it is asked once per process however many test modules import it.
GIT = resolve_git()
