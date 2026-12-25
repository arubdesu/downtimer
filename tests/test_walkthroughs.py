"""Every row in the Resolutions window opens a walkthrough that exists.

A row names a task in docs/common-downtime-tasks.md by its `**Walkthrough key:**`, directly or
through its category's default, and the app renders that section behind its (i) button. A key the
document lacks would open nothing, so this walks every `make_resolution` call in the daemon. Every
section is also checked for the shape the popover and the Help book show: numbered steps first,
then *Why this was flagged*.
"""

import ast
import glob
import os
import re
import sys
import unittest

import categories
import resolution_model
import resolutions
import resolvers_git

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import help_book  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
TASKS_DOC = os.path.join(ROOT, "docs", "common-downtime-tasks.md")
KEY_LINE = re.compile(r"^\s*- \*\*Walkthrough key:\*\* `([a-z0-9-]+)`\s*$", re.M)


def document_keys() -> list:
    with open(TASKS_DOC) as handle:
        return KEY_LINE.findall(handle.read())


WHY_HEADING = re.compile(r"^#+ Why this was flagged$")


def walkthrough_shape_fault(section: str) -> str:
    """Why `section` is not shaped as the window shows a walkthrough, or "" when it is.

    The heading and its key line, then numbered steps before anything else, so the (i) popover
    opens on what to do; then a *Why this was flagged* heading with prose under it, which says what
    the check measured and how to spot a wrong suggestion. Only steps may sit between the key line
    and that heading.
    """
    lines = section.split("\n")
    key_line = next((i for i, line in enumerate(lines) if KEY_LINE.match(line)), None)
    if key_line is None:
        return "no key line"
    following = [line for line in lines[key_line + 1 :] if line.strip()]
    if not following or not re.match(r"^1\. ", following[0]):
        return "the key line is not followed by numbered step 1"
    why = next((i for i, line in enumerate(following) if WHY_HEADING.match(line)), None)
    if why is None:
        return "no Why this was flagged heading after the steps"
    if not any(re.match(r"^\d+\. ", line) for line in following[:why]):
        return "no numbered step before Why this was flagged"
    under = following[why + 1 : why + 2]
    if not under or under[0].startswith("#"):
        return "Why this was flagged says nothing"
    return ""


def resolution_calls():
    """(file, line, category expression, walkthrough expression or None) per make_resolution."""
    for path in sorted(glob.glob(os.path.join(ROOT, "daemon", "*.py"))):
        with open(path) as handle:
            tree = ast.parse(handle.read())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name != "make_resolution":
                continue
            keywords = {keyword.arg: keyword.value for keyword in node.keywords}
            yield (
                os.path.basename(path),
                node.lineno,
                keywords.get("category"),
                keywords.get("walkthrough"),
            )


class EveryRowHasAWalkthrough(unittest.TestCase):
    def setUp(self) -> None:
        self.keys = document_keys()

    def test_keys_are_unique_in_the_document(self) -> None:
        self.assertEqual(len(self.keys), len(set(self.keys)))

    def test_every_category_default_exists_in_the_document(self) -> None:
        missing = sorted(set(categories.CATEGORY_WALKTHROUGHS.values()) - set(self.keys))
        self.assertEqual(missing, [])

    def test_every_category_has_a_walkthrough_or_holds_confirmations_only(self) -> None:
        defaulted = set(categories.CATEGORY_WALKTHROUGHS)
        confirmations = set(categories.CONFIRMATION_ONLY_CATEGORIES)
        self.assertEqual(defaulted & confirmations, set())
        self.assertEqual(sorted(set(categories.keys()) - defaulted - confirmations), [])

    def test_every_git_class_names_a_walkthrough_the_document_has(self) -> None:
        for state, spec in resolvers_git.GIT_CLASS_ORDER:
            self.assertIn(spec.get("walkthrough"), self.keys, state)

    def test_every_make_resolution_call_reaches_a_walkthrough(self) -> None:
        unreached = []
        for module, line, category, walkthrough in resolution_calls():
            if module == "resolution_model.py":
                continue  # the definition's own body
            if isinstance(walkthrough, ast.Constant):
                if walkthrough.value not in self.keys:
                    unreached.append("{}:{} names {!r}".format(module, line, walkthrough.value))
                continue
            if walkthrough is not None:
                # A computed key: only the git classes, checked against the table above.
                if ast.unparse(walkthrough) != "spec['walkthrough']":
                    unreached.append("{}:{} computes its key".format(module, line))
                continue
            if module == "resolutions.py" and ast.unparse(category) == "unread_category":
                # The row standing in for a category whose artifact did not read: each of them.
                keys = list(resolutions.UNREADABLE_ROW_CATEGORIES)
            else:
                keys = [self.category_of(module, category)]
            for key in keys:
                if key not in categories.CATEGORY_WALKTHROUGHS:
                    unreached.append("{}:{} category {} has no default".format(module, line, key))
        self.assertEqual(unreached, [])

    def category_of(self, module: str, category) -> str:
        if isinstance(category, ast.Constant):
            return str(category.value)
        if isinstance(category, ast.Name):
            # A module's CATEGORY constant, as jetbrains_toolbox, pkg_receipts and
            # self_updaters spell their own.
            loaded = __import__(module[:-3])
            return str(getattr(loaded, category.id, "<{}>".format(category.id)))
        return "<{}>".format(ast.unparse(category) if category is not None else "none")

    def test_every_walkthrough_opens_with_steps_then_why_it_was_flagged(self) -> None:
        with open(TASKS_DOC) as handle:
            text = handle.read()
        sections = help_book.walkthrough_sections(text)
        self.assertEqual([key for key, _ in sections], self.keys)
        misshapen = [
            "{}: {}".format(key, fault)
            for key, section in sections
            for fault in [walkthrough_shape_fault(section)]
            if fault
        ]
        self.assertEqual(misshapen, [])

    def test_the_shape_check_names_a_walkthrough_without_steps_or_why(self) -> None:
        good = "### 1. Do it\n\n- **Walkthrough key:** `do-it`\n\n1. Run it.\n\n" + (
            "#### Why this was flagged\n\nIt measured a thing.\n\n#### Trigger\n\n- t\n"
        )
        self.assertEqual(walkthrough_shape_fault(good), "")
        prose_first = good.replace("1. Run it.", "Some prose.\n\n1. Run it.")
        self.assertIn("numbered step", walkthrough_shape_fault(prose_first))
        no_why = good.replace("#### Why this was flagged\n\nIt measured a thing.\n\n", "")
        self.assertIn("Why this was flagged", walkthrough_shape_fault(no_why))
        empty_why = good.replace("It measured a thing.\n\n", "")
        self.assertIn("says nothing", walkthrough_shape_fault(empty_why))
        why_first = good.replace("1. Run it.\n\n", "").replace(
            "It measured a thing.", "It measured a thing.\n\n1. Run it."
        )
        self.assertIn("numbered step", walkthrough_shape_fault(why_first))

    def test_a_row_carries_its_categorys_walkthrough_unless_it_names_its_own(self) -> None:
        default = resolution_model.make_resolution("reference-clones", "t", "d")
        self.assertEqual(default["walkthrough"], "shallow-clone-swap")
        named = resolution_model.make_resolution(
            "mac-app-store", "t", "d", walkthrough="remove-superseded-apple-app"
        )
        self.assertEqual(named["walkthrough"], "remove-superseded-apple-app")


if __name__ == "__main__":
    unittest.main()
