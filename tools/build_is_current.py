#!/usr/bin/env managed_python3
"""Say whether the installed Downtimer.app was built from this checkout's sources as they are now.

Reads the bundle's Info.plist for the source fingerprint build.sh stamped into it, recomputes the
tree's with source_fingerprint.py, and on a mismatch names the files that differ by comparing the
per-file manifest the build left in the bundle. Read-only, standard library only.
"""

import argparse
import json
import os
import plistlib
import sys
from typing import Dict, List, Optional

import source_fingerprint

DEFAULT_APP = os.path.expanduser("~/Applications/Downtimer.app")
FINGERPRINT_KEY = "DowntimerSourceFingerprint"
BUILD_TIME_KEY = "DowntimerBuildTimeUTC"
MANIFEST_RELATIVE = os.path.join("Contents", "Resources", "source-manifest.json")
EXIT_STALE = 1
# argparse exits 2 on a usage error as well; both mean nothing was compared.
EXIT_BUNDLE_UNREADABLE = 2
EXIT_TREE_UNREADABLE = 3


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--app", default=DEFAULT_APP, help="the bundle to check (default: %(default)s)"
    )
    parser.add_argument(
        "--root",
        default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        help="the checkout to compare against (default: the one containing this tool)",
    )
    args = parser.parse_args(argv)
    info_path = os.path.join(args.app, "Contents", "Info.plist")
    try:
        with open(info_path, "rb") as handle:
            info = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError) as error:
        print("unreadable: {}: {}".format(info_path, error), file=sys.stderr)
        return EXIT_BUNDLE_UNREADABLE
    installed = info.get(FINGERPRINT_KEY)
    built = info.get(BUILD_TIME_KEY, "at an unknown time")
    if not isinstance(installed, str) or not installed:
        # Not stale: nothing says what it was built from, and unknown is not a mismatch.
        print(
            "unreadable: {} has no {}; it was built before builds were fingerprinted "
            "(CFBundleVersion {})".format(args.app, FINGERPRINT_KEY, info.get("CFBundleVersion")),
            file=sys.stderr,
        )
        return EXIT_BUNDLE_UNREADABLE
    # A root without build.sh fingerprints as an empty tree, which would match nothing honestly.
    if not os.path.isfile(os.path.join(args.root, "build.sh")):
        print("unreadable: {} is not a Downtimer checkout".format(args.root), file=sys.stderr)
        return EXIT_TREE_UNREADABLE
    tree_digests = source_fingerprint.file_digests(args.root)
    tree = source_fingerprint.combined_fingerprint(tree_digests)
    if tree == installed:
        print("current: built {}, fingerprint {}".format(built, installed))
        return 0
    print("stale: installed {} built {}; tree is {}".format(installed, built, tree))
    installed_digests = manifest_digests(os.path.join(args.app, MANIFEST_RELATIVE))
    if installed_digests is None:
        print("  changed files unknown: the bundle has no readable {}".format(MANIFEST_RELATIVE))
        return EXIT_STALE
    for line in changed_files(installed_digests, tree_digests):
        print("  " + line)
    return EXIT_STALE


def manifest_digests(path: str) -> Optional[Dict[str, str]]:
    """The manifest's per-file digests, or None when it is absent or not a manifest."""
    try:
        with open(path) as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    if manifest.get("schema") != source_fingerprint.MANIFEST_SCHEMA:
        return None
    files = manifest.get("files")
    if not isinstance(files, dict):
        return None
    return {str(path): str(digest) for path, digest in files.items()}  # keys and values as str


def changed_files(installed: Dict[str, str], tree: Dict[str, str]) -> List[str]:
    """`modified`, `added` (in the tree, not the build) and `removed` lines, sorted by path."""
    lines = []
    for relative in sorted(set(installed) | set(tree)):
        if relative not in installed:
            lines.append("added    " + relative)
        elif relative not in tree:
            lines.append("removed  " + relative)
        elif installed[relative] != tree[relative]:
            lines.append("modified " + relative)
    return lines


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
