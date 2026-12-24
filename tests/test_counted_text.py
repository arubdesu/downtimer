"""A count and its noun agree, and a finding keeps one identity whatever its count.

`dtcommon.counted` is the one place daemon text picks a wording by count, so it is also the one
place a localization layer would hook. A finding's title is part of how the window and the snooze
file recognize it across reloads by its `title_key`, because "1 app" becoming "2 apps" changes a
word as well as a digit. The AST walk keeps the "(s)" shorthand from
coming back anywhere in the daemon.
"""

import ast
import os
import re
import unittest
from typing import Dict, List, Optional, Tuple

import dtcommon
import resolution_model
import resolutions
import snoozes

# A letter then "(s)", "(es)", "(ies)" or "(y/ies)": "app(s)", "index(es)", "entr(ies)".
PLURAL_SHORTHAND = re.compile(r"[A-Za-z]\((?:s|es|ies|y/ies)\)")


def shorthand_plurals(sources: Optional[Dict[str, str]] = None) -> List[Tuple[str, int, str]]:
    """(module, line, text) for every string constant in `sources`, or in daemon/, with one."""
    if sources is None:
        daemon = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")
        sources = {}
        for name in sorted(os.listdir(daemon)):
            if name.endswith(".py"):
                with open(os.path.join(daemon, name)) as handle:
                    sources[name] = handle.read()
    found: List[Tuple[str, int, str]] = []
    for module, text in sources.items():
        # Every str constant, docstrings and the literal parts of f-strings included.
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if PLURAL_SHORTHAND.search(node.value):
                    found.append((module, node.lineno, node.value))
    return found


class CountedAgrees(unittest.TestCase):
    def test_zero_is_plural(self) -> None:
        self.assertEqual(dtcommon.counted(0, "app"), "0 apps")

    def test_one_is_singular(self) -> None:
        self.assertEqual(dtcommon.counted(1, "app"), "1 app")

    def test_two_is_plural(self) -> None:
        self.assertEqual(dtcommon.counted(2, "app"), "2 apps")

    def test_an_irregular_plural_is_given_rather_than_guessed(self) -> None:
        self.assertEqual(dtcommon.counted(1, "repository", "repositories"), "1 repository")
        self.assertEqual(dtcommon.counted(3, "repository", "repositories"), "3 repositories")

    def test_a_verb_after_the_noun_agrees_with_it(self) -> None:
        self.assertEqual(dtcommon.counted(1, "app has", "apps have"), "1 app has")
        self.assertEqual(dtcommon.counted(2, "app has", "apps have"), "2 apps have")
        self.assertEqual(dtcommon.plural_form(1, "is", "are"), "is")
        self.assertEqual(dtcommon.plural_form(0, "is", "are"), "are")

    def test_the_category_is_cldr_english(self) -> None:
        self.assertEqual(
            [dtcommon.plural_category(count) for count in (0, 1, 2, 11)],
            ["other", "one", "other", "other"],
        )


class ACountedTitleKeepsItsIdentity(unittest.TestCase):
    def row(self, count: int) -> resolution_model.Resolution:
        return resolution_model.make_resolution(
            "autopkg-recipes", key="autopkg-recipes.no-usable-install", count=count
        )

    def test_the_title_agrees_with_its_count(self) -> None:
        self.assertEqual(self.row(1)["title"], "1 app has recipes but no usable .install")
        self.assertEqual(self.row(2)["title"], "2 apps have recipes but no usable .install")

    def test_the_key_does_not_depend_on_the_count(self) -> None:
        # What the window matches on: the same at 1 and at 2, where the masked title is not.
        self.assertEqual(self.row(1)["title_key"], self.row(2)["title_key"])

    def test_a_recount_from_two_to_one_turns_singular(self) -> None:
        self.assertEqual(
            resolution_model.recount_title(self.row(2), 1),
            "1 app has recipes but no usable .install",
        )

    def test_a_title_without_a_key_is_left_as_written(self) -> None:
        row = resolution_model.make_resolution("unused-apps", "3 of 5 left", "", count=2)
        self.assertEqual(row["title"], "3 of 5 left")
        self.assertEqual(row["title_key"], "")

    def test_a_row_without_a_key_still_has_its_leading_number_moved(self) -> None:
        self.assertEqual(resolution_model.recount_title({"title": "3 of 5 left"}, 2), "2 of 5 left")

    def test_a_title_with_values_is_said_again_with_them(self) -> None:
        row = resolution_model.make_resolution(
            "go-cache",
            key="build-caches.over-threshold",
            title_args={"tool": "Go", "over": "1.2 GB", "threshold": "1.0 GB"},
            count=2,
        )
        self.assertEqual(row["title"], "2 lines clear Go's cache, 1.2 GB over its 1.0 GB threshold")
        self.assertEqual(
            resolution_model.recount_title(row, 1),
            "1 line clear Go's cache, 1.2 GB over its 1.0 GB threshold",
        )

    def test_the_unused_apps_row_has_its_key(self) -> None:
        row = resolutions.resolve_unused_apps(
            [{"app": "Dusty", "path": "/Applications/Dusty.app", "days_idle": 300}]
        )[0]
        self.assertEqual(row["title"], "1 app unused long enough to be worth removing")
        self.assertEqual(row["title_key"], "unused-apps.unused")

    def test_a_snooze_names_the_finding_the_same_at_one_and_at_two(self) -> None:
        # The masked titles differ ("# app has", "# apps have"); the shapes must not.
        self.assertNotEqual(
            snoozes.title_shape(self.row(1)["title"]), snoozes.title_shape(self.row(2)["title"])
        )
        one = dict(self.row(1))
        two = dict(self.row(2))
        self.assertEqual(snoozes.finding_shape(one), snoozes.finding_shape(two))


class NoShorthandPlurals(unittest.TestCase):
    def test_no_string_in_the_daemon_writes_a_plural_as_s_in_parentheses(self) -> None:
        stray = ["{} line {}: {!r}".format(*site) for site in shorthand_plurals()]
        self.assertEqual(stray, [], "use dtcommon.counted or dtcommon.plural_form")

    def test_the_walk_finds_each_spelling(self) -> None:
        source = (
            'X = "{} app(s)"\nY = f"{n} index(es)"\n"""entr(ies)"""\nZ = "parked (s) alone"\n'
            'W = "cop(y/ies)"\n'
        )
        # Sorted: ast.walk is breadth-first, so an f-string's parts come after a plain module line.
        found = sorted(line for _, line, _ in shorthand_plurals({"fixture.py": source}))
        self.assertEqual(found, [1, 2, 3, 5])


if __name__ == "__main__":
    unittest.main()
