"""Every finding title and failure reason has a fixed key, and a finding is recognized by it.

The key is what the window, the snooze file and `churn.jsonl` match a finding on, so it has to
exist for every title, name one message only, and survive a build that rewords the English. The
AST walks are over the daemon's source rather than a runtime sweep, because a title nobody's
fixture provokes is exactly the one that would slip through.
"""

import ast
import datetime
import json
import os
import re
import string
import sys
import tempfile
import unittest
from typing import Dict, List, Tuple
from unittest import mock

import categories
import churn
import resolution_model
import snoozes
import text_keys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
)
import text_catalog  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON = os.path.join(REPO_ROOT, "daemon")
# `<category or area>.<slug>`, lowercase words joined by hyphens on both sides.
KEY_FORMAT = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\.[a-z0-9]+(?:-[a-z0-9]+)*$")
# A string constant shaped like a key but naming a file, which is not a key.
FILE_SUFFIXES = (".json", ".jsonl", ".log", ".plist", ".py", ".db", ".lock")
CATALOG = os.path.join(
    REPO_ROOT, "app", "Sources", "Downtimer", "Resources", "Localizable.xcstrings"
)


def daemon_trees() -> List[Tuple[str, ast.AST]]:
    """(module, tree) for every daemon module but the registry itself."""
    found: List[Tuple[str, ast.AST]] = []
    for name in sorted(os.listdir(DAEMON)):
        if name.endswith(".py") and name != "text_keys.py":
            with open(os.path.join(DAEMON, name)) as handle:
                found.append((name, ast.parse(handle.read())))
    return found


def called(node: ast.AST, name: str) -> bool:
    if not isinstance(node, ast.Call):
        return False
    function = node.func
    return getattr(function, "id", getattr(function, "attr", "")) == name


def resolution_calls() -> List[Tuple[str, ast.Call]]:
    # A comprehension over every module's every make_resolution call.
    return [
        (module, node)
        for module, tree in daemon_trees()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and called(node, "make_resolution")
    ]


def failure_calls() -> List[Tuple[str, str, ast.Call]]:
    """(module, `dtcommon` or `text_keys`, call) for every failure reason constructed."""
    found = []
    for module, tree in daemon_trees():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            if node.func.attr == "failure" and isinstance(owner, ast.Name):
                if owner.id in ("dtcommon", "text_keys"):
                    found.append((module, owner.id, node))
    return found


def registry_literal_keys(name: str) -> List[str]:
    """The keys of the `name` dict literal in text_keys.py as written, repeats included: a
    dict literal keeps the last of two equal keys and says nothing."""
    with open(os.path.join(DAEMON, "text_keys.py")) as handle:
        tree = ast.parse(handle.read())
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == name:
            assert isinstance(node.value, ast.Dict)
            # Comprehension: each literal key's string.
            return [
                str(key.value)
                for key in node.value.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            ]
    raise AssertionError("no {} in text_keys.py".format(name))


class EveryTitleHasAKey(unittest.TestCase):
    def test_every_resolver_passes_a_key_and_no_wording(self) -> None:
        unkeyed = []
        worded = []
        for module, node in resolution_calls():
            names = {keyword.arg for keyword in node.keywords}
            if "key" not in names:
                unkeyed.append("{}:{}".format(module, node.lineno))
            if names & {"title", "noun", "plural"} or len(node.args) > 1:
                worded.append("{}:{}".format(module, node.lineno))
        self.assertGreater(len(resolution_calls()), 50, "the walk found the call sites")
        self.assertEqual(unkeyed, [], "make_resolution without key=")
        self.assertEqual(worded, [], "a resolver's English belongs in text_keys.TITLES")

    def test_every_literal_key_at_a_call_site_is_registered(self) -> None:
        unknown = []
        for module, node in resolution_calls():
            for keyword in node.keywords:
                value = keyword.value
                if keyword.arg == "key" and isinstance(value, ast.Constant):
                    if str(value.value) not in text_keys.TITLES:
                        unknown.append("{}:{} {!r}".format(module, node.lineno, value.value))
        self.assertEqual(unknown, [])

    def test_every_key_shaped_string_in_the_daemon_is_registered_and_every_key_is_used(
        self,
    ) -> None:
        # Table-driven rows pass a key through a variable, so the tables' literals are read too.
        prefixes = {entry["key"] for entry in categories.CATEGORIES} | text_keys.AREAS
        seen = set()
        for _, tree in daemon_trees():
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                    continue
                text = node.value
                if not KEY_FORMAT.match(text) or text.endswith(FILE_SUFFIXES):
                    continue
                if text.split(".", 1)[0] in prefixes:
                    seen.add(text)
        self.assertEqual(sorted(seen - set(text_keys.TITLES)), [], "unregistered keys")
        self.assertEqual(sorted(set(text_keys.TITLES) - seen), [], "keys no resolver writes")

    def test_no_key_is_written_twice_and_each_has_the_format(self) -> None:
        for name in ("TITLES", "REASONS"):
            written = registry_literal_keys(name)
            repeated = sorted({key for key in written if written.count(key) > 1})
            self.assertEqual(repeated, [], "{} names a key twice".format(name))
        prefixes = {entry["key"] for entry in categories.CATEGORIES} | text_keys.AREAS
        for key in text_keys.TITLES:
            self.assertRegex(key, KEY_FORMAT)
            self.assertIn(key.split(".", 1)[0], prefixes, key)

    def test_no_two_keys_carry_the_same_title(self) -> None:
        # A copy of an entry under a second key is two identities for one message.
        by_title: Dict[text_keys.Title, List[str]] = {}
        for key, title in text_keys.TITLES.items():
            by_title.setdefault(title, []).append(key)
        self.assertEqual([keys for keys in by_title.values() if len(keys) > 1], [])

    def test_every_title_renders_at_one_and_at_several(self) -> None:
        for key, title in text_keys.TITLES.items():
            args = {
                name: "value"
                for text in title
                for _, name, _, _ in string.Formatter().parse(text)
                if name and name != "count"
            }
            for count in (1, 3):
                rendered = text_keys.title_text(key, count, args)
                self.assertNotIn("{", rendered, key)
            if "{count}" in title.other:
                self.assertIn("3", text_keys.title_text(key, 3, args), key)


class EveryReasonHasAKey(unittest.TestCase):
    def test_every_reason_is_a_registered_literal_constructed_once(self) -> None:
        constructed: List[str] = []
        problems = []
        for module, owner, node in failure_calls():
            first = node.args[0] if node.args else None
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                problems.append("{}:{} reason is not a literal".format(module, node.lineno))
                continue
            reason = first.value
            constructed.append(reason)
            if reason not in text_keys.REASONS:
                problems.append("{}:{} {} is not in REASONS".format(module, node.lineno, reason))
            elif (text_keys.REASONS[reason] is None) != (owner == "dtcommon"):
                # English in REASONS is written by text_keys.failure, so it exists once.
                problems.append("{}:{} {} through {}".format(module, node.lineno, reason, owner))
        self.assertEqual(problems, [])
        repeated = sorted({reason for reason in constructed if constructed.count(reason) > 1})
        self.assertEqual(repeated, [], "a reason key names one message")
        self.assertEqual(sorted(set(text_keys.REASONS) - set(constructed)), [], "unused reasons")

    def test_a_counted_reason_agrees_with_its_count(self) -> None:
        self.assertEqual(text_keys.failure("check_errors", count=1)["text"], "1 check error")
        self.assertEqual(text_keys.failure("check_errors", count=2)["text"], "2 check errors")
        with self.assertRaises(KeyError):
            text_keys.failure("macos_behind")


class TheCatalogHasTheDaemonsEnglish(unittest.TestCase):
    def test_the_catalog_is_current(self) -> None:
        with open(CATALOG) as handle:
            current = handle.read()
        self.assertEqual(text_catalog.render(json.loads(current)), current)

    def test_a_generated_entry_the_daemon_dropped_is_removed_and_app_literals_are_kept(
        self,
    ) -> None:
        tool = text_catalog
        with open(CATALOG) as handle:
            catalog = json.load(handle)
        catalog["strings"]["unused-apps.gone"] = tool.entry_for(text_keys.fixed("gone"))
        rendered = json.loads(tool.render(catalog))["strings"]
        self.assertNotIn("unused-apps.gone", rendered)
        self.assertIn("%lld apps", rendered)

    def test_a_counted_key_has_both_forms_with_the_count_as_its_argument(self) -> None:
        with open(CATALOG) as handle:
            strings = json.load(handle)["strings"]
        plural = strings["unused-apps.unused"]["localizations"]["en"]["variations"]["plural"]
        self.assertEqual(
            plural["one"]["stringUnit"]["value"], "%lld app unused long enough to be worth removing"
        )
        self.assertEqual(
            plural["other"]["stringUnit"]["value"],
            "%lld apps unused long enough to be worth removing",
        )
        # A title naming a value besides the count waits for arguments: no entry yet.
        self.assertNotIn("build-caches.over-threshold", strings)


REWORDED = text_keys.Title(
    "{count} app nobody opens for long enough to keep",
    "{count} apps nobody opens for long enough to keep",
)


def unused_row(reworded: bool = False) -> resolution_model.Resolution:
    """The unused-apps finding as one build writes it, or as a build that reworded it does."""
    titles = dict(text_keys.TITLES, **({"unused-apps.unused": REWORDED} if reworded else {}))
    with mock.patch.object(text_keys, "TITLES", titles):
        return resolution_model.make_resolution(
            "unused-apps",
            key="unused-apps.unused",
            count=2,
            items=[resolution_model.item("Dusty", "/Applications/Dusty.app")],
        )


class ARewordedTitleIsTheSameFinding(unittest.TestCase):
    """A build that rewords a title between two runs has not closed the finding."""

    def setUp(self) -> None:
        self.before, self.after = unused_row(), unused_row(reworded=True)
        self.assertNotEqual(self.before["title"], self.after["title"], "the fixture rewords")

    def test_it_is_not_churn(self) -> None:
        directory = tempfile.mkdtemp(prefix="downtimer-text-keys-")
        light = {"key": "thirdparty", "passed": False}
        for stamp, row in (
            ("2026-12-18T00:00:00Z", self.before),
            ("2026-12-18T01:00:00Z", self.after),
        ):
            with open(os.path.join(directory, "resolutions.json"), "w") as handle:
                json.dump({"resolutions": [row]}, handle)
            self.assertIsNone(churn.record(directory, [light], stamp))
        self.assertEqual(len(churn.read_lines(os.path.join(directory, churn.CHURN_FILENAME))), 1)

    def test_a_count_moving_is_still_churn(self) -> None:
        moved = dict(self.after, count=3)
        self.assertNotEqual(churn.finding_identity(self.after), churn.finding_identity(moved))

    def test_its_snooze_still_holds(self) -> None:
        now = datetime.datetime(2026, 12, 18, tzinfo=datetime.timezone.utc)
        record, error = snoozes.new_record(dict(self.before), "", "", "1w", now)
        self.assertEqual(error, "")
        row = dict(self.after)
        self.assertEqual(snoozes.mark_rows([row], record, now), snoozes.STATE_ACTIVE)

    def test_a_snooze_taken_before_keys_existed_still_holds(self) -> None:
        now = datetime.datetime(2026, 12, 18, tzinfo=datetime.timezone.utc)
        record, _ = snoozes.new_record(dict(self.before), "", "", "1w", now)
        # The stored `other` form a build with title_forms recorded, `{count}` left in.
        record["finding"] = "{count} apps unused long enough to be worth removing"
        row = dict(unused_row())
        self.assertEqual(snoozes.mark_rows([row], record, now), snoozes.STATE_ACTIVE)


if __name__ == "__main__":
    unittest.main()
