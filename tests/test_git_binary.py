"""The suite's git falls back to the shim whenever xcrun cannot name a usable binary."""

import os
import subprocess
import tempfile
import unittest
import unittest.mock
from typing import Any

import git_binary


def answering(returncode: int, stdout: str) -> Any:
    """A `subprocess.run` that answers every call as xcrun would have."""

    def run(argv: Any, **keywords: Any) -> Any:
        del keywords
        return subprocess.CompletedProcess(argv, returncode, stdout, "")

    return run


def raising(error: Exception) -> Any:
    """A `subprocess.run` that fails the way a missing or stuck xcrun does."""

    def run(argv: Any, **keywords: Any) -> Any:
        del argv, keywords
        raise error

    return run


class TheResolvedGitIsUsableOrTheShim(unittest.TestCase):
    def resolved(self, run: Any) -> str:
        with unittest.mock.patch.object(git_binary.subprocess, "run", run):
            return git_binary.resolve_git()

    def test_an_executable_answer_is_used(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            binary = os.path.join(directory, "git")
            with open(binary, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(binary, 0o755)
            self.assertEqual(self.resolved(answering(0, binary + "\n")), binary)

    def test_a_failing_xcrun_is_the_shim(self) -> None:
        self.assertEqual(self.resolved(answering(1, "")), git_binary.SHIM)

    def test_a_path_that_is_not_an_executable_file_is_the_shim(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plain = os.path.join(directory, "git")
            with open(plain, "w") as handle:
                handle.write("not a program\n")
            for answer in (plain, directory, os.path.join(directory, "absent")):
                with self.subTest(answer=answer):
                    self.assertEqual(self.resolved(answering(0, answer)), git_binary.SHIM)

    def test_a_missing_or_stuck_xcrun_is_the_shim(self) -> None:
        for raised in (FileNotFoundError("xcrun"), subprocess.TimeoutExpired("xcrun", 10)):
            with self.subTest(raised=type(raised).__name__):
                self.assertEqual(self.resolved(raising(raised)), git_binary.SHIM)


if __name__ == "__main__":
    unittest.main()
