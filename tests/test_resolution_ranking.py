"""tools/resolution_ranking.py, which build.sh runs to bundle the Side Quests wheel's weights.

The real table is the operator's to edit, so nothing here asserts one of its values: the coverage
test asks only that every category with work is ranked exactly once, and the parser is tested on
`tests/fixtures/resolution-ranking.md`, whose JSON the Swift `SideQuestsTests` read too.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest
from typing import Dict, List

import categories

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import resolution_ranking  # noqa: E402  pylint: disable=wrong-import-position

RANKING_DOC = os.path.join(ROOT, "docs", "resolution-ranking.md")
FIXTURE_DOC = os.path.join(ROOT, "tests", "fixtures", "resolution-ranking.md")
FIXTURE_JSON = os.path.join(ROOT, "tests", "fixtures", "resolution-ranking.json")


def read(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def table_categories(markdown: str) -> List[str]:
    """Every backticked first cell of a six-column table row, repeats kept, so a category ranked
    twice is counted twice rather than collapsed the way the parser's dictionary would."""
    found = []
    for line in markdown.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 6 and cells[0].startswith("`"):
            found.append(cells[0].strip("`"))
    return found


class EveryCategoryWithWorkIsRanked(unittest.TestCase):
    def test_every_category_with_work_is_in_the_table_exactly_once(self) -> None:
        # Modeled on `test_the_guided_flow_map_names_every_category`: read from the table, so a
        # category added to categories.py and not ranked, or ranked twice, fails.
        ranked = table_categories(read(RANKING_DOC))
        with_work = [
            key for key in categories.keys() if key not in categories.CONFIRMATION_ONLY_CATEGORIES
        ]
        counts = {key: ranked.count(key) for key in with_work}
        self.assertEqual({key: count for key, count in counts.items() if count != 1}, {})

    def test_confirmed_categories_are_not_ranked(self) -> None:
        ranked = set(table_categories(read(RANKING_DOC)))
        self.assertEqual(ranked & set(categories.CONFIRMATION_ONLY_CATEGORIES), set())

    def test_the_real_document_parses(self) -> None:
        # What build.sh runs: a document the tool refuses is a failed build.
        ranking = resolution_ranking.parse(read(RANKING_DOC))
        self.assertTrue(ranking["rules"])
        self.assertTrue(ranking["expert_words"])


class TheParser(unittest.TestCase):
    def test_the_fixture_turns_into_the_json_the_swift_tests_read(self) -> None:
        # One file both halves read: the Swift weighting tests decode it, and this proves it is
        # exactly what the tool writes for the fixture table.
        rendered = resolution_ranking.render(resolution_ranking.parse(read(FIXTURE_DOC)))
        self.assertEqual(rendered, read(FIXTURE_JSON))

    def test_main_writes_the_file_build_sh_bundles(self) -> None:
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        output = os.path.join(directory, "resolution-ranking.json")
        self.assertEqual(resolution_ranking.main([FIXTURE_DOC, output]), 0)
        self.assertEqual(read(output), read(FIXTURE_JSON))

    def test_rules_keep_document_order_and_ticks(self) -> None:
        rules = resolution_ranking.parse(read(FIXTURE_DOC))["rules"]
        assert isinstance(rules, list)
        self.assertEqual(
            [(rule["key"], rule["ticked"]) for rule in rules],
            [
                ("blocking", True),
                ("effort", True),
                ("impact", True),
                ("findings", False),
                ("expert-off", False),
            ],
        )

    def edited(self, old: str, new: str) -> Dict[str, object]:
        text = read(FIXTURE_DOC)
        self.assertIn(old, text)
        return resolution_ranking.parse(text.replace(old, new))

    def test_the_direction_is_read_from_the_words(self) -> None:
        rules = self.edited(
            "Then lower effort before higher effort.", "Then higher effort before lower effort."
        )["rules"]
        assert isinstance(rules, list)
        self.assertEqual(rules[1]["order"], "descending")

    def test_a_rule_naming_nothing_sortable_fails(self) -> None:
        with self.assertRaises(resolution_ranking.RankingError):
            self.edited("Then higher impact before lower impact.", "Then alphabetical order.")

    def test_a_score_outside_one_to_three_fails(self) -> None:
        with self.assertRaises(resolution_ranking.RankingError):
            self.edited("| Pull | [x] | 1 | 2 |", "| Pull | [x] | 5 | 2 |")

    def test_a_category_ranked_twice_fails(self) -> None:
        with self.assertRaises(resolution_ranking.RankingError):
            self.edited("| `pre-commit` | Move a hook pin |", "| `git-repos` | Move a hook pin |")

    def test_columns_are_found_by_name_not_position(self) -> None:
        text = (
            read(FIXTURE_DOC)
            .replace(
                "| Category | Kind of work | Expert | Effort | Impact | Why |",
                "| Impact | Effort | Expert | Category | Kind of work | Why |",
            )
            .replace("| `git-repos` | Pull | [x] | 1 | 2 |", "| 2 | 1 | [x] | `git-repos` | Pull |")
        )
        # Only the first row was rewritten, so the parser stops at the second, whose cells no
        # longer match the header: the point is that the first was read by name.
        with self.assertRaises(resolution_ranking.RankingError):
            resolution_ranking.parse(text)
        first_row_only = "\n".join(
            line for line in text.splitlines() if not line.startswith("| `") or "git-repos" in line
        )
        rows = resolution_ranking.parse(first_row_only)["categories"]
        self.assertEqual(rows, {"git-repos": {"expert": True, "effort": 1, "impact": 2}})

    def test_a_missing_section_fails(self) -> None:
        with self.assertRaises(resolution_ranking.RankingError):
            self.edited("## How the wheel sorts", "## Sorting")

    def test_the_output_is_json(self) -> None:
        self.assertIsInstance(json.loads(read(FIXTURE_JSON)), dict)
