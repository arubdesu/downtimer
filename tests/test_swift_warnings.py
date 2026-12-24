"""Every Swift compile the gate and the release build run treats a warning as an error.

Tools version 5.9 has no package setting for it, so each `swift build` and `swift test` in
run-tests.sh and build.sh passes `-Xswiftc -warnings-as-errors`. An invocation without it
compiles a deprecated call, or any other warning, and the gate passes anyway. -Xswiftc reaches
every target SwiftPM compiles, so the flag is only this package's own while Package.swift has no
package dependencies: a dependency's warnings would fail this build.
"""

import os
import re
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLAG = "-Xswiftc -warnings-as-errors"
# A command, not a mention: a heading's `"swift test"` and a comment's `swift build` are skipped.
INVOCATION = re.compile(r'(?<!["`])\bswift (?:build|test)\b(?!["`])')


def swift_invocations(script: str) -> list[tuple[int, str]]:
    """Each line of `script` that runs `swift build` or `swift test`, comments left out."""
    with open(os.path.join(REPO_ROOT, script)) as handle:
        lines = handle.read().splitlines()
    found = []
    for number, line in enumerate(lines, 1):
        if line.lstrip().startswith("#"):
            continue
        if INVOCATION.search(line):
            found.append((number, line.strip()))
    return found


class WarningsAreErrors(unittest.TestCase):
    def test_every_swift_compile_in_the_gate_and_the_release_build_carries_the_flag(
        self,
    ) -> None:
        for script in ("run-tests.sh", "build.sh"):
            invocations = swift_invocations(script)
            self.assertTrue(invocations, "{} runs no swift build or swift test".format(script))
            for number, line in invocations:
                self.assertIn(
                    FLAG,
                    line,
                    "{}:{} compiles Swift without {}, so a warning passes: {}".format(
                        script, number, FLAG, line
                    ),
                )

    def test_the_package_has_no_dependency_the_flag_would_reach(self) -> None:
        with open(os.path.join(REPO_ROOT, "app", "Package.swift")) as handle:
            manifest = handle.read()
        for marker in (".package(", ".product("):
            self.assertFalse(
                marker in manifest,
                "a package dependency gets -warnings-as-errors too; decide how its warnings are "
                "handled in run-tests.sh and build.sh before adding it",
            )


if __name__ == "__main__":
    unittest.main()
