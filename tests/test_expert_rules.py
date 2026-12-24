"""tools/expert_rules.py, which lists the code's expert rules beside the operator's table.

The list is how the operator stays responsible for what the code marks expert beyond their table,
so it has to name every rule the Swift has, and say truthfully which ones a table word covers.
"""

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import expert_rules  # noqa: E402  pylint: disable=wrong-import-position
import resolution_ranking  # noqa: E402  pylint: disable=wrong-import-position

FIXTURE_DOC = os.path.join(ROOT, "tests", "fixtures", "resolution-ranking.md")


def read(path: str) -> str:
    with open(path) as handle:
        return handle.read()


class ExpertRulesBlock(unittest.TestCase):
    def test_every_swift_rule_is_read(self) -> None:
        # Counted independently of the tool's pattern: every `rule(name:` call in the Swift.
        source = read(expert_rules.SWIFT_SOURCE)
        calls = re.findall(r"^\s+rule\(name:", source, re.M)
        self.assertEqual(len(expert_rules.swift_rules(source)), len(calls))
        self.assertGreater(len(calls), 0)

    def test_a_rule_a_table_word_covers_says_so_and_the_rest_name_empty_boxes(self) -> None:
        ranking = resolution_ranking.parse(read(FIXTURE_DOC))
        block = expert_rules.render(
            [
                ("runs as root", r"(^\s*|[;&|(]\s*)sudo\s"),
                ("rewrites a remote", r"\bgh\s+repo\s+sync\b"),
            ],
            ranking,
        )
        rows = [
            line
            for line in block.splitlines()
            if line.startswith("| runs") or line.startswith("| rewrites")
        ]
        self.assertIn("command word `sudo`", rows[0])
        self.assertIn(
            "\\|", rows[0], "a pipe in a pattern is escaped so the table keeps its columns"
        )
        # The fixture's empty boxes, in its order.
        self.assertIn("`unused-apps`, `staged-updates`, `mac-app-store`", rows[1])

    def test_the_block_replaces_only_itself(self) -> None:
        document = "before\n\n" + expert_rules.BEGIN + "\nold\n" + expert_rules.END + "\nafter\n"
        updated = expert_rules.replace_block(
            document, expert_rules.BEGIN + "\nnew\n" + expert_rules.END
        )
        self.assertEqual(
            updated, "before\n\n" + expert_rules.BEGIN + "\nnew\n" + expert_rules.END + "\nafter\n"
        )
        appended = expert_rules.replace_block("table\n", "BLOCK")
        self.assertEqual(appended, "table\n\nBLOCK\n")

    def test_the_document_is_current(self) -> None:
        document = read(expert_rules.RANKING_DOCUMENT)
        rules = expert_rules.swift_rules(read(expert_rules.SWIFT_SOURCE))
        block = expert_rules.render(rules, resolution_ranking.parse(document))
        self.assertEqual(expert_rules.replace_block(document, block), document)


if __name__ == "__main__":
    unittest.main()
