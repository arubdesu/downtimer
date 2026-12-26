"""tools/renumber_decisions.py's links to a decision's heading, which carry its number twice."""

import contextlib
import io
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from typing import List, Tuple

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
)
import renumber_decisions  # noqa: E402  pylint: disable=wrong-import-position

DECISIONS = """## 1. A first, `quoted` decision

## 2. Submodule history is removed only after every submodule was read, and what each holds is named

## 3. `managed_python3` runs the suite
"""
# Spelled in pieces, so the tool's own scan of tests/*.py never reads these as links to repair.
LINKED = "decisions" + ".md#"
SECOND = (
    "submodule-history-is-removed-only-after-every-submodule-was-read-and-what-each-holds-is-named"
)


class DecisionLinks(unittest.TestCase):
    def setUp(self) -> None:
        self.numbers = renumber_decisions.heading_numbers(DECISIONS)

    def test_a_heading_slug_is_githubs(self) -> None:
        self.assertEqual(
            self.numbers,
            {"a-first-quoted-decision": 1, SECOND: 2, "managed_python3-runs-the-suite": 3},
        )

    def test_a_slug_with_an_underscore_is_a_link_too(self) -> None:
        text = "[9](" + LINKED + "9-managed_python3-runs-the-suite)"
        repaired, problems = renumber_decisions.repair_anchors(text, self.numbers, own=False)
        self.assertEqual(repaired, "[3](" + LINKED + "3-managed_python3-runs-the-suite)")
        self.assertEqual(len(problems), 1)

    def test_a_link_from_another_file_gets_its_headings_number_in_text_and_anchor(self) -> None:
        links = "decision [{}](" + LINKED + "{}-{}) and [{}](docs/" + LINKED + "{}-{})"
        text = links.format(7, 7, SECOND, 8, 8, "a-first-quoted-decision")
        repaired, problems = renumber_decisions.repair_anchors(text, self.numbers, own=False)
        self.assertEqual(repaired, links.format(2, 2, SECOND, 1, 1, "a-first-quoted-decision"))
        self.assertEqual(len(problems), 2)

    def test_a_bare_anchor_counts_inside_decisions_md_alone(self) -> None:
        text = "see (" + "#5-a-first-quoted-decision)"
        repaired, problems = renumber_decisions.repair_anchors(text, self.numbers, own=True)
        self.assertEqual(repaired, "see (" + "#1-a-first-quoted-decision)")
        self.assertEqual(len(problems), 1)
        # In another file a bare anchor is that file's own heading, and is left alone.
        repaired, problems = renumber_decisions.repair_anchors(text, self.numbers, own=False)
        self.assertEqual((repaired, problems), (text, []))

    def test_a_correct_link_is_untouched_and_an_unknown_one_is_reported_not_guessed(self) -> None:
        correct = "[2](" + LINKED + "2-{})".format(SECOND)
        self.assertEqual(
            renumber_decisions.repair_anchors(correct, self.numbers, own=False), (correct, [])
        )
        unknown = "[3](" + LINKED + "3-no-such-decision)"
        repaired, problems = renumber_decisions.repair_anchors(unknown, self.numbers, own=False)
        self.assertEqual(repaired, unknown)
        self.assertEqual(problems, ["#3-no-such-decision names no decision heading"])


class ARun(unittest.TestCase):
    """main() over a checkout of its own: decisions.md and a README that links to it."""

    def setUp(self) -> None:
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="renumber-decisions-test."))
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "docs").mkdir()
        (self.root / "docs" / "decisions.md").write_text(DECISIONS)
        for name, value in (
            ("REPO_ROOT", self.root),
            ("DECISIONS", self.root / "docs" / "decisions.md"),
            ("CITING_GLOBS", ("README.md", "docs/*.md")),
        ):
            original = getattr(renumber_decisions, name)
            setattr(renumber_decisions, name, value)
            self.addCleanup(setattr, renumber_decisions, name, original)

    def run_tool(self, *arguments: str) -> Tuple[int, str]:
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            status = renumber_decisions.main(list(arguments))
        return status, printed.getvalue()

    def readme(self, links: List[str]) -> None:
        (self.root / "README.md").write_text(" ".join(links) + "\n")

    def test_a_run_repairs_a_wrong_number_and_exits_0(self) -> None:
        self.readme(["[7](docs/" + LINKED + "7-a-first-quoted-decision)"])
        status, output = self.run_tool("--check")
        self.assertEqual(status, 1, output)
        status, output = self.run_tool()
        self.assertEqual(status, 0, output)
        self.assertEqual(
            (self.root / "README.md").read_text(),
            "[1](docs/" + LINKED + "1-a-first-quoted-decision)\n",
        )
        self.assertEqual(self.run_tool("--check")[0], 0)

    def test_a_link_that_names_no_heading_fails_the_run_and_is_named(self) -> None:
        self.readme(
            [
                "[7](docs/" + LINKED + "7-a-first-quoted-decision)",
                "[4](docs/" + LINKED + "4-no-such-decision)",
            ]
        )
        status, output = self.run_tool()
        self.assertEqual(status, 1, output)
        self.assertIn("repaired 1 link(s)", output)
        self.assertIn("README.md: #4-no-such-decision names no decision heading", output)
        self.assertIn("1 link(s) name no decision heading", output)
        self.assertIn("[1](docs/" + LINKED + "1-", (self.root / "README.md").read_text())
        self.assertIn("[4](docs/" + LINKED + "4-no-", (self.root / "README.md").read_text())
        self.assertEqual(self.run_tool("--check")[0], 1)


if __name__ == "__main__":
    unittest.main()
