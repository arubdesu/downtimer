"""Locate the osquery Thrift bindings, wherever this extension is running from.

Import this before `import osquery`. It exists because the bindings are not present in
managed_python3 or the system Python, so the app bundle vendors them into
Contents/Resources/vendor and the extensions add that directory to sys.path themselves.

Search order:
  1. VENDOR_DIR_ENV, if set - lets a caller point at any directory
  2. ../vendor relative to this file - the layout inside the app bundle
  3. already importable - a venv, or a real install
"""

import os
import sys

VENDOR_DIR_ENV = "DOWNTIMER_VENDOR_DIR"
VENDOR_DIRNAME = "vendor"


def add_vendor_to_path() -> str:
    """Returns the directory added, or "" if the bindings were already importable.

    Bytecode writing is disabled first: inside the bundle these directories are covered by
    CodeResources, and one __pycache__ write invalidates the code signature. build.sh ships
    precompiled bytecode, so this costs nothing.
    """
    sys.dont_write_bytecode = True

    override = os.environ.get(VENDOR_DIR_ENV, "")
    candidates = [override] if override else []
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(os.path.dirname(here), VENDOR_DIRNAME))

    for candidate in candidates:
        if candidate and os.path.isdir(candidate) and candidate not in sys.path:
            sys.path.insert(0, candidate)
            return candidate
    return ""


def require_osquery() -> str:
    """Add the vendor path and confirm the bindings import, with an actionable error if not."""
    added = add_vendor_to_path()
    try:
        import osquery  # noqa: F401  # type: ignore[import-untyped]
    except ImportError as import_error:
        raise SystemExit(
            "osquery Thrift bindings not importable ({}).\n"
            "  Looked in: {}\n"
            "  Set {} to a directory containing them, or run build.sh to vendor them "
            "into the app bundle.".format(import_error, added or "sys.path only", VENDOR_DIR_ENV)
        ) from import_error
    return added
