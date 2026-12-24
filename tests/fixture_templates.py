"""Fixture repositories built once per test class and handed to each test as a fresh copy.

Building a repo with a bare remote is a dozen git processes; copying the result is a directory
copy. A template lives in a directory its class owns, is never given to a test, and is never
written after it is built, so no test can see another's changes - each one gets its own copy.

The trap is any absolute path git recorded while building: in a copy, a remote's URL still names
the template's remote. Every caller points each one at the copy's own with git itself (`git
remote set-url`) rather than by editing config text, so quoting stays git's business. A URL left
behind cannot reach a template either: it names the `.partial` directory the build ran in, which
is gone by the time anything is copied, so it fails loudly - 37 tests, measured - instead of
quietly sharing a remote.
"""

import os
import shutil
from typing import Callable


def templated(directory: str, build: Callable[[str], None]) -> str:
    """`directory`, built by `build` the first time anything asks for it.

    `build` writes under a sibling name that is renamed into place only once it returns, so a
    build that fails part way leaves nothing a later test could copy as though it were whole.
    """
    if os.path.isdir(directory):
        return directory
    partial = directory + ".partial"
    shutil.rmtree(partial, ignore_errors=True)
    try:
        build(partial)
        os.rename(partial, directory)
    finally:
        # Gone after a successful rename; a failed build's remains otherwise.
        shutil.rmtree(partial, ignore_errors=True)
    return directory


def copy_template(source: str, destination: str) -> str:
    """A copy of one template repository at `destination`, parents created, links kept as links."""
    shutil.copytree(source, destination, symlinks=True)
    return destination
