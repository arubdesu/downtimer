#!/usr/bin/env managed_python3
"""A digest of the source files a build of Downtimer is made from, computed without git.

The commit id in the bundle's short version stays the same across every uncommitted rebuild, and
`-mod` says only that something differs. This names the tree itself: sha256 of each bundled file,
then one sha256 over the sorted `path NUL digest` lines, shortened to 12 hex characters. build.sh
stamps it into Info.plist and writes the per-file manifest into the bundle; build_is_current.py
recomputes it here to say whether the installed app was built from this tree. Standard library
only, because both run under managed_python3 with no venv.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import sys
from typing import Dict, List

# What build.sh copies into the bundle, plus what decides how the binaries and the bundle are
# built. daemon/*.py and not daemon/**: build.sh copies the top level only, and a file it does not
# copy cannot make the installed app differ from the tree.
BUNDLED_PATTERNS = (
    "daemon/*.py",
    "sidecar/*.py",
    "app/Sources/**",
    "app/Package.swift",
    "app/LaunchAgents/*.plist",
    # The Icon Composer document build.sh compiles into Assets.car and the .icns.
    "app/Icon/**",
    "docs/common-downtime-tasks.md",
    # The Help book's sources and its generator: build.sh renders them into the bundle.
    "docs/work-mac.md",
    "docs/help/*.md",
    # The images a Help page shows, which the generator copies into the book.
    "docs/help/images/**",
    "tools/help_book.py",
    "docs/resolution-ranking.md",
    "tools/resolution_ranking.py",
    "LICENSE",
    # Thrift's Apache-2.0 LICENSE and NOTICE, which build.sh copies into the bundle.
    "third-party/**",
    "vendor-requirements.txt",
    "build.sh",
)
# Ignored whatever .gitignore says: neither is source, and both appear beside source files.
ALWAYS_IGNORED = ("__pycache__", ".DS_Store")
FINGERPRINT_LENGTH = 12
MANIFEST_SCHEMA = 1
READ_CHUNK_BYTES = 1 << 20


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--root",
        default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        help="the checkout to fingerprint (default: the one containing this tool)",
    )
    parser.add_argument("--manifest", help="also write the per-file digests to this JSON file")
    parser.add_argument(
        "--list",
        action="store_true",
        help="print every file the build reads, one per line, whatever .gitignore says, and stop",
    )
    args = parser.parse_args(argv)
    if args.list:
        # .gitignore is not applied: build.sh's globs copy an ignored file all the same, and
        # tools/release.sh refuses any of these the commit does not have.
        for relative in bundled_files(args.root, linked_folders=True):
            if not any(part in ALWAYS_IGNORED for part in relative.split("/")):
                print(relative)
        return 0
    digests = file_digests(args.root)
    fingerprint = combined_fingerprint(digests)
    if args.manifest:
        manifest = {"schema": MANIFEST_SCHEMA, "fingerprint": fingerprint, "files": digests}
        with open(args.manifest, "w") as handle:
            json.dump(manifest, handle, indent=1, sort_keys=True)
            handle.write("\n")
    # stdout is the fingerprint alone, because build.sh captures it.
    print(fingerprint)
    return 0


def file_digests(root: str) -> Dict[str, str]:
    """Relative path to sha256 hex, for every bundled file under `root` that is not ignored."""
    ignore_patterns = gitignore_patterns(root)
    digests: Dict[str, str] = {}
    for relative in bundled_files(root):
        if not is_ignored(relative, ignore_patterns):
            digests[relative] = file_sha256(os.path.join(root, relative))
    return digests


def gitignore_patterns(root: str) -> List[str]:
    """The root .gitignore's patterns, read as text: no git, so this works on an export too."""
    try:
        with open(os.path.join(root, ".gitignore")) as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    # Comments, blanks and negations dropped; a negation would re-include, and none is used here.
    return [line.strip() for line in lines if line.strip() and line.strip()[0] not in "#!"]


def bundled_files(root: str, linked_folders: bool = False) -> List[str]:
    """Every file matching BUNDLED_PATTERNS, as sorted POSIX relative paths. os.walk never enters
    a symlinked folder, whose files build.sh copies all the same, so `linked_folders` adds each
    such folder itself, for --list, where tools/release.sh refuses it."""
    found = set()
    for pattern in BUNDLED_PATTERNS:
        if pattern.endswith("/**"):
            top = os.path.join(root, pattern[: -len("/**")])
            for directory, subdirectories, names in os.walk(top):
                # Pruned in place so os.walk never descends into a cache directory.
                subdirectories[:] = [name for name in subdirectories if name not in ALWAYS_IGNORED]
                for name in subdirectories:
                    if linked_folders and os.path.islink(os.path.join(directory, name)):
                        found.add(os.path.relpath(os.path.join(directory, name), root))
                for name in names:
                    found.add(os.path.relpath(os.path.join(directory, name), root))
            continue
        directory, name_pattern = os.path.split(pattern)
        try:
            names = os.listdir(os.path.join(root, directory))
        except OSError:
            continue
        for name in fnmatch.filter(names, name_pattern):
            if os.path.isfile(os.path.join(root, directory, name)):
                found.add(os.path.join(directory, name))
    # Sorted on the POSIX form, so the order never depends on the walk or the platform separator.
    return sorted(path.replace(os.sep, "/") for path in found)


def is_ignored(relative: str, patterns: List[str]) -> bool:
    """Whether any path component, or the path itself, matches a gitignore-style pattern.

    A subset of gitignore: a pattern without an inner slash matches any component, one with an
    inner slash matches the path from the root, and a trailing slash means a directory.
    """
    components = relative.split("/")
    if any(component in ALWAYS_IGNORED for component in components):
        return True
    for raw in patterns:
        pattern = raw.rstrip("/")
        directory_only = raw.endswith("/")
        if "/" in pattern.lstrip("/"):
            anchored = pattern.lstrip("/")
            # A directory pattern also covers everything below it.
            if fnmatch.fnmatchcase(relative, anchored) or relative.startswith(anchored + "/"):
                return True
            continue
        # Directory patterns match a parent component only; the last component is the file.
        candidates = components[:-1] if directory_only else components
        if any(fnmatch.fnmatchcase(component, pattern.lstrip("/")) for component in candidates):
            return True
    return False


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(READ_CHUNK_BYTES), b""):  # until read returns b""
            digest.update(chunk)
    return digest.hexdigest()


def combined_fingerprint(digests: Dict[str, str]) -> str:
    """One digest over the paths and their digests, so a rename changes it as an edit does."""
    combined = hashlib.sha256()
    for relative in sorted(digests):
        combined.update("{}\0{}\n".format(relative, digests[relative]).encode())
    return combined.hexdigest()[:FINGERPRINT_LENGTH]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
