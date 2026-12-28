"""The GitHub issue forms in .github/ISSUE_TEMPLATE, and the app's Help > Report an Issue… link.

The app opens the bug report form by file name and fills two fields by id, both constants in
app/Sources/Downtimer/IssueReport.swift. GitHub ignores a template or a field it cannot find, so
a renamed form or id would open a blank page with no error: this reads the constants from the
Swift source and holds them to the form. PyYAML ships with MacAdmins Python, the suite's
interpreter.
"""

import os
import re
import unittest
from typing import Any, Dict, List

import yaml

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORMS = os.path.join(REPO_ROOT, ".github", "ISSUE_TEMPLATE")
SWIFT = os.path.join(REPO_ROOT, "app", "Sources", "Downtimer", "IssueReport.swift")
# GitHub's form schema: an id is letters, digits, `-` and `_`.
ID_FORMAT = re.compile(r"^[A-Za-z0-9_-]+$")


def load(name: str) -> Dict[str, Any]:
    with open(os.path.join(FORMS, name), encoding="utf-8") as handle:
        loaded = yaml.safe_load(handle)
    assert isinstance(loaded, dict), name
    return loaded


def swift_constant(name: str) -> str:
    with open(SWIFT, encoding="utf-8") as handle:
        source = handle.read()
    found = re.search(r'static let %s = "([^"]+)"' % re.escape(name), source)
    assert found, "%s is not a string constant in IssueReport.swift" % name
    return found.group(1)


def form_names() -> List[str]:
    return sorted(name for name in os.listdir(FORMS) if name != "config.yml")


class IssueFormTests(unittest.TestCase):
    def test_each_form_parses_with_unique_well_formed_ids(self) -> None:
        self.assertEqual(form_names(), ["bug_report.yml", "idea_or_confusion.yml"])
        for name in form_names():
            form = load(name)
            for key in ("name", "description", "body"):
                self.assertTrue(form.get(key), "%s has no %s" % (name, key))
            ids = [element["id"] for element in form["body"] if "id" in element]
            self.assertEqual(len(ids), len(set(ids)), name)
            for element_id in ids:
                self.assertRegex(element_id, ID_FORMAT, name)
            for element in form["body"]:
                self.assertIn("attributes", element, name)
                if element["type"] != "markdown":
                    self.assertTrue(element["attributes"].get("label"), name)

    def test_the_app_names_the_bug_form_and_two_of_its_text_fields(self) -> None:
        template = swift_constant("template")
        self.assertIn(template, form_names())
        fields = {element.get("id"): element for element in load(template)["body"]}
        for constant in ("versionField", "macOSField"):
            field_id = swift_constant(constant)
            self.assertIn(field_id, fields, constant)
            # The values are free text, which only a text field holds as written.
            self.assertIn(fields[field_id]["type"], ("input", "textarea"), field_id)

    def test_the_bug_form_asks_how_it_was_installed(self) -> None:
        body = load("bug_report.yml")["body"]
        install = [element for element in body if element.get("id") == "install"]
        options = install[0]["attributes"]["options"]
        self.assertIn("Install for me only (~/Applications)", options)
        self.assertIn("Install for all users of this computer (/Applications)", options)

    def test_config_links_slack_and_private_security_reporting(self) -> None:
        config = load("config.yml")
        self.assertIs(config["blank_issues_enabled"], True)
        urls = [link["url"] for link in config["contact_links"]]
        self.assertEqual(
            urls,
            [
                "https://www.macadmins.org",
                "https://github.com/arubdesu/downtimer/security/advisories/new",
            ],
        )
        with open(os.path.join(REPO_ROOT, "SECURITY.md"), encoding="utf-8") as handle:
            self.assertIn(urls[1], handle.read())


if __name__ == "__main__":
    unittest.main()
