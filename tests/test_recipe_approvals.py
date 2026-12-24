"""The operator's recipe approvals live in a file downtimer reads and never rewrites.

`approved` used to be a field of the recipe map, which light 3 rewrites every run, so a hand edit
landing between one run's read and its rename was replaced by the copy that run read first. The
answers now live in `autopkg-recipe-approvals.json` beside the map. Every file here is a fixture
under a temp directory.
"""

import hashlib
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional

import checks_autopkg
import dtconfig
import host_guard
import recipe_approvals
import recipe_index
import resolution_model
import resolutions
import test_install_target
from test_executable_absence import make_bundle, managed_index, provenance_index, usage_index
from typed_fixtures import map_entry

INSTALL_ID = "com.example.install.Thing"


def sha256(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def approvals_document(approvals: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"schema": recipe_approvals.APPROVALS_SCHEMA, "approvals": approvals}


class TempDir(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-approvals-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.map_path = os.path.join(self.root, "autopkg-recipe-map.json")
        self.approvals_path = os.path.join(self.root, recipe_approvals.APPROVALS_FILENAME)

    def write_approvals(self, document: Any) -> None:
        with open(self.approvals_path, "w") as handle:
            handle.write(document if isinstance(document, str) else json.dumps(document))


OLD_MAP_ENTRIES: List[Dict[str, Any]] = [
    {"app": "Thing", "recipe": "Thing.install", "approved": False, "confidence": "exact"},
    {"app": "Fuzz", "recipe": "Fuzzy.install", "approved": True, "confidence": "fuzzy"},
    {"app": "Plain", "recipe": "Plain.install", "approved": True, "confidence": "exact"},
    {"app": "Waits", "recipe": "Waits.install", "approved": None, "confidence": "fuzzy"},
    {"app": "Toolbox IDE", "recipe": "", "approved": None},
]


class TheMoveLosesNoAnswer(TempDir):
    """A map written before the approvals file holds the only copy of the operator's answers."""

    def test_every_boolean_moves_once_and_the_file_is_then_only_read(self) -> None:
        moved = recipe_approvals.read(self.map_path, OLD_MAP_ENTRIES, move=True)
        self.assertEqual(moved["state"], recipe_approvals.STATE_MOVED)
        expected = {"Thing|Thing.install": False, "Fuzz|Fuzzy.install": True}
        expected["Plain|Plain.install"] = True
        self.assertEqual(moved["answers"], expected)
        self.assertEqual(recipe_approvals.read_file(self.approvals_path)["answers"], expected)
        before = sha256(self.approvals_path)
        # A later map with different answers is never written over the file.
        later = [dict(OLD_MAP_ENTRIES[0], approved=True)]
        again = recipe_approvals.read(self.map_path, later, move=True)
        self.assertEqual(again["state"], recipe_approvals.STATE_FILE)
        self.assertIs(again["answers"]["Thing|Thing.install"], False)
        self.assertEqual(sha256(self.approvals_path), before)

    def test_a_file_that_appears_first_is_never_replaced(self) -> None:
        self.write_approvals(approvals_document([]))
        before = sha256(self.approvals_path)
        error = recipe_approvals.create_once(self.approvals_path, {"Thing|Thing.install": True})
        self.assertEqual(error, recipe_approvals.FILE_EXISTS)
        self.assertEqual(sha256(self.approvals_path), before)
        self.assertEqual([name for name in os.listdir(self.root) if ".tmp." in name], [])

    def test_a_reader_other_than_light_3_never_moves(self) -> None:
        found = recipe_approvals.read(self.map_path, OLD_MAP_ENTRIES, move=False)
        self.assertEqual(found["state"], recipe_approvals.STATE_IN_MAP)
        self.assertIs(found["answers"]["Thing|Thing.install"], False)
        self.assertFalse(os.path.exists(self.approvals_path))

    def test_a_map_with_no_answers_creates_nothing(self) -> None:
        found = recipe_approvals.read(self.map_path, OLD_MAP_ENTRIES[3:], move=True)
        self.assertEqual(found["state"], recipe_approvals.STATE_ABSENT)
        self.assertFalse(os.path.exists(self.approvals_path))


class AnUnreadableFileApprovesNothing(TempDir):
    """Read as empty, a damaged file turns every vetoed exact match back into an approval."""

    def assert_unreadable(self, document: Any, says: str) -> None:
        self.write_approvals(document)
        found = recipe_approvals.read(self.map_path, OLD_MAP_ENTRIES, move=True)
        self.assertEqual(found["state"], recipe_approvals.STATE_UNREADABLE)
        self.assertEqual(found["answers"], {})
        self.assertIn(says, found["error"])
        self.assertIn("no recipe is approved", recipe_approvals.describe(found)[0])

    def test_json_that_will_not_parse(self) -> None:
        self.assert_unreadable('{"schema": 1, "approvals": [', "could not read")

    def test_a_foreign_schema(self) -> None:
        self.assert_unreadable({"schema": 9, "approvals": []}, "expected 1")

    def test_an_entry_without_a_recipe(self) -> None:
        self.assert_unreadable(approvals_document([{"app": "Thing", "approved": False}]), "[0]")

    def test_an_answer_that_is_not_a_boolean(self) -> None:
        document = approvals_document([{"app": "A", "recipe": "A.install", "approved": "no"}])
        self.assert_unreadable(document, "not true, false or null")

    def test_two_answers_that_contradict(self) -> None:
        both = [
            {"app": "A", "recipe": "A.install", "approved": True},
            {"app": "A", "recipe": "A.install", "approved": False},
        ]
        self.assert_unreadable(approvals_document(both), "both true and false")

    def test_control_a_valid_file_reads(self) -> None:
        listed: List[Dict[str, Any]] = [
            {"app": "A", "recipe": "A.install", "approved": False},
            {"app": "B", "recipe": "B.install", "approved": None},
        ]
        self.write_approvals(approvals_document(listed))
        found = recipe_approvals.read(self.map_path, [], move=True)
        self.assertEqual(found["state"], recipe_approvals.STATE_FILE)
        self.assertEqual(found["answers"], {"A|A.install": False})

    def test_unreadable_withholds_even_the_exact_match_default(self) -> None:
        key = recipe_approvals.key("Thing", "Thing.install")
        self.assertIsNone(recipe_approvals.verdict({}, key, "exact", unreadable=True))
        self.assertIs(recipe_approvals.verdict({}, key, "exact"), True)
        self.assertIsNone(recipe_approvals.verdict({}, key, "fuzzy"))
        self.assertIs(recipe_approvals.verdict({key: False}, key, "exact"), False)


class TheClassificationReadsTheFile(unittest.TestCase):
    """The verdict the light and `--bootstrap` act on comes from the approvals file."""

    def refreshed(self, answers: Dict[str, bool], unreadable: bool = False) -> Optional[bool]:
        root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        make_bundle(root, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        option: recipe_index.RecipeOption = {
            "identifier": INSTALL_ID,
            "shortname": "Thing",
            "recipe_type": "install",
            "repo": "fixture-recipes",
            "repo_configured": True,
        }
        entries = checks_autopkg.refresh_map_entries(
            checks_autopkg.scan_installed_apps([root]),
            {"thing": {"install": [option]}},
            answers,
            {},
            usage_index(),
            managed_index(),
            provenance_index([]),
            set(),
            {},
            "",
            answers_unreadable=unreadable,
        )
        return entries[0]["approved"]

    def test_an_unreadable_file_leaves_an_exact_match_unapproved(self) -> None:
        self.assertIsNone(self.refreshed({}, unreadable=True))

    def test_control_an_exact_match_is_approved_by_default(self) -> None:
        self.assertIs(self.refreshed({}), True)


class TheMapKeepsOnlyWhatWasMeasured(TempDir):
    def test_the_map_is_written_without_approved(self) -> None:
        entry = map_entry(app="Thing", recipe="Thing.install", approved=False)
        checks_autopkg.write_recipe_map(self.map_path, [entry], {})
        with open(self.map_path) as handle:
            written = json.load(handle)
        self.assertNotIn("approved", written["entries"][0])
        self.assertEqual(written["entries"][0]["recipe"], "Thing.install")
        self.assertIn(recipe_approvals.APPROVALS_FILENAME, written["note"])

    def test_the_approvals_follow_a_relocated_map(self) -> None:
        live = os.path.join(self.root, "live")
        scratch = os.path.join(self.root, "scratch")
        config: Dict[str, Any] = {
            "status_path": os.path.join(live, "status.json"),
            "autopkg": {"recipe_map_path": os.path.join(live, "autopkg-recipe-map.json")},
        }
        dtconfig.relocate_status(config, os.path.join(scratch, "status.json"))
        moved_map = config["autopkg"]["recipe_map_path"]
        self.assertEqual(
            recipe_approvals.approvals_path(moved_map),
            os.path.join(scratch, recipe_approvals.APPROVALS_FILENAME),
        )


class Light3MovesTheAnswersOnce(test_install_target.Fixtures):
    """Light 3 is the one place the move happens, and the map it writes after holds no answer."""

    def old_map(self) -> str:
        map_path = os.path.join(self.root, "support", "autopkg-recipe-map.json")
        os.makedirs(os.path.dirname(map_path))
        with open(map_path, "w") as handle:
            json.dump({"schema": 2, "entries": OLD_MAP_ENTRIES}, handle)
        return map_path

    def test_the_answers_move_and_the_map_drops_them(self) -> None:
        map_path = self.old_map()
        light = self.run_light([map_entry(app="Thing", recipe="Thing.install")], map_path)
        approvals = recipe_approvals.read_file(recipe_approvals.approvals_path(map_path))
        self.assertEqual(approvals["state"], recipe_approvals.STATE_FILE)
        self.assertIs(approvals["answers"]["Thing|Thing.install"], False)
        with open(map_path) as handle:
            written = json.load(handle)
        self.assertEqual([entry for entry in written["entries"] if "approved" in entry], [])
        self.assertTrue([line for line in light["details"] if "moved 3 answers" in line])

    def test_a_failed_move_leaves_the_map_as_it_was(self) -> None:
        map_path = self.old_map()
        before = sha256(map_path)
        with unittest.mock.patch.object(
            recipe_approvals, "create_once", return_value="could not create: fixture"
        ):
            light = self.run_light([map_entry(app="Thing", recipe="Thing.install")], map_path)
        self.assertEqual(sha256(map_path), before)
        self.assertFalse(os.path.exists(recipe_approvals.approvals_path(map_path)))
        self.assertTrue([line for line in light["details"] if "not rewritten" in line])


class TheWindowReadsTheFile(test_install_target.Fixtures):
    """`autopkg-overrides` counts fuzzy matches awaiting review from the approvals file."""

    def overrides_row(self, approvals: Any) -> resolution_model.Resolution:
        support = os.path.join(self.root, "support")
        os.makedirs(support)
        map_path = os.path.join(support, "autopkg-recipe-map.json")
        entry = {
            "app": "Fuzz",
            "path": self.apps,
            "state": checks_autopkg.STATE_NEEDS_OVERRIDE,
            "recipe": "Fuzzy.install",
            "confidence": "fuzzy",
            "install_target": recipe_index.INSTALL_TARGET_VERIFIED,
        }
        with open(map_path, "w") as handle:
            json.dump({"schema": 2, "entries": [entry]}, handle)
        if approvals is not None:
            with open(os.path.join(support, recipe_approvals.APPROVALS_FILENAME), "w") as handle:
                handle.write(approvals if isinstance(approvals, str) else json.dumps(approvals))
        with unittest.mock.patch.object(
            resolution_model.dtcommon,
            "read_user_domain",
            host_guard.preference_reader(
                {resolution_model.AUTOPKG_PREFERENCES_DOMAIN: {"RECIPE_OVERRIDE_DIRS": []}}
            ),
        ):
            rows = resolutions.resolve_autopkg_overrides({"autopkg": {"recipe_map_path": map_path}})
        (row,) = [row for row in rows if row["category"] == "autopkg-overrides"]
        return row

    def test_an_answer_in_the_file_ends_the_wait(self) -> None:
        approved = approvals_document(
            [{"app": "Fuzz", "recipe": "Fuzzy.install", "approved": True}]
        )
        self.assertNotIn("awaiting review", self.overrides_row(approved)["detail"])

    def test_control_no_answer_waits(self) -> None:
        self.assertIn("1 awaiting review", self.overrides_row(None)["detail"])

    def test_an_unreadable_file_is_named_on_the_row(self) -> None:
        detail = self.overrides_row("not json")["detail"]
        self.assertIn("None is approved", detail)
        self.assertIn(recipe_approvals.APPROVALS_FILENAME, detail)


if __name__ == "__main__":
    unittest.main()
