"""An override autopkg refuses on trust blocks light 3, and every row that runs it says so.

Fixtures only: each override and the recipe files its trust info names are written under a
temporary directory, and the report is built inside a scene, so nothing reads the host's
`~/Library/AutoPkg`.
"""

import hashlib
import os
import plistlib
import shutil
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Set

import artifacts
import override_munki
import override_trust
import resolutions
import team_managed
from recheck_scenes import SCENARIOS, Scene, failure

PARENT_ID = "com.example.install.Fixture"


def sha256(path: str) -> str:
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def write(path: str, text: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    return path


def write_override(
    directory: str,
    stem: str,
    identifier: str,
    trust: Optional[Dict[str, Any]],
) -> str:
    """What `autopkg make-override` and `update-trust-info` leave: a plist with trust info."""
    recipe: Dict[str, Any] = {"Identifier": identifier, "ParentRecipe": PARENT_ID}
    if trust is not None:
        recipe["ParentRecipeTrustInfo"] = trust
    path = os.path.join(directory, stem + ".recipe")
    with open(path, "wb") as handle:
        plistlib.dump(recipe, handle)
    return path


def trusted(**sections: Dict[str, str]) -> Dict[str, Any]:
    """Trust info recording each named file's hash as it is now, per section."""
    # A dict comprehension per section: name -> the entry autopkg writes for that file.
    return {
        section: {name: {"path": path, "sha256_hash": sha256(path)} for name, path in files.items()}
        for section, files in sections.items()
    }


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="dt-override-trust-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.overrides = os.path.join(self.root, "RecipeOverrides")
        os.makedirs(self.overrides)
        self.parent = write(os.path.join(self.root, "repo", "Fixture.install.recipe"), "v1")
        self.processor = write(os.path.join(self.root, "repo", "FixtureProcessor.py"), "p1")
        self.script = write(os.path.join(self.root, "repo", "scripts", "postinstall"), "s1")

    def override(self, trust: Optional[Dict[str, Any]], stem: str = "Fixture.install") -> str:
        return write_override(self.overrides, stem, "local." + stem.lower(), trust)

    def full_trust(self) -> Dict[str, Any]:
        return trusted(
            parent_recipes={PARENT_ID: self.parent},
            non_core_processors={"FixtureProcessor": self.processor},
            scripts={"scripts/postinstall": self.script},
        )


class EachRecordedFileIsHashed(Case):
    def test_unchanged_files_match(self) -> None:
        verdict = override_trust.verdict_of(self.override(self.full_trust()))
        self.assertEqual((verdict["state"], verdict["differs"]), (override_trust.STATE_MATCHES, []))

    def test_a_changed_file_in_each_section_is_a_refusal_naming_it(self) -> None:
        for changed, label in (
            (self.parent, "parent recipe " + PARENT_ID),
            (self.processor, "processor FixtureProcessor"),
            (self.script, "script scripts/postinstall"),
        ):
            with self.subTest(label=label):
                path = self.override(self.full_trust())
                with open(changed) as handle:
                    original = handle.read()
                write(changed, original + " pulled")
                verdict = override_trust.verdict_of(path)
                write(changed, original)
                self.assertEqual(verdict["state"], override_trust.STATE_DIFFERS)
                self.assertEqual(verdict["differs"], [label])

    def test_a_missing_recorded_file_is_unknown_not_a_refusal(self) -> None:
        path = self.override(self.full_trust())
        os.remove(self.parent)
        verdict = override_trust.verdict_of(path)
        self.assertEqual(verdict["state"], override_trust.STATE_UNKNOWN)
        self.assertIn("not at its recorded path", verdict["unknown"])
        self.assertEqual(override_trust.failures([verdict]), [])

    def test_one_differing_file_refuses_whatever_else_could_not_be_compared(self) -> None:
        path = self.override(self.full_trust())
        os.remove(self.script)
        write(self.parent, "v2")
        verdict = override_trust.verdict_of(path)
        self.assertEqual(verdict["state"], override_trust.STATE_DIFFERS)

    def test_yaml_unreadable_and_malformed_overrides_are_unknown(self) -> None:
        yaml = write(os.path.join(self.overrides, "Other.install.recipe.yaml"), "Identifier: x\n")
        unreadable = write(os.path.join(self.overrides, "Broken.install.recipe"), "<plist>")
        malformed = write_override(self.overrides, "Odd.install", "local.odd", {"scripts": []})
        for path in (yaml, unreadable, malformed):
            with self.subTest(path=os.path.basename(path)):
                self.assertEqual(
                    override_trust.verdict_of(path)["state"], override_trust.STATE_UNKNOWN
                )

    def test_no_trust_info_blocks_nothing(self) -> None:
        verdict = override_trust.verdict_of(self.override(None))
        self.assertEqual(verdict["state"], override_trust.STATE_NO_TRUST_INFO)
        self.assertEqual(override_trust.failures([verdict]), [])
        self.assertEqual(override_trust.resolve([verdict]), [])


class TheRowsAndTheReason(Case):
    def refused(self) -> List[override_trust.Verdict]:
        self.override(self.full_trust())
        write(self.parent, "v2")
        return override_trust.survey([self.overrides])

    def test_a_refusal_blocks_with_the_diff_then_the_retrust_command(self) -> None:
        rows = override_trust.resolve(self.refused())
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["category"], row["title_key"], row["blocks_light"]),
            ("autopkg-overrides", override_trust.DIFFERS_KEY, True),
        )
        self.assertEqual(
            [entry["command"] for entry in row["items"]],
            ["autopkg verify-trust-info -vv local.fixture.install"],
        )
        self.assertEqual(
            [entry.get("retrust_command") for entry in row["items"]],
            ["autopkg update-trust-info local.fixture.install"],
        )
        self.assertNotIn("update-trust-info", row["command_note"], "the pane shows it")
        self.assertIn("Re-trusting without reading the diff defeats the check", row["command_note"])
        self.assertEqual(row["walkthrough"], "retrust-override")

    def test_withheld_it_blocks_nothing(self) -> None:
        rows = override_trust.resolve(self.refused(), withheld=True)
        self.assertEqual([row["blocks_light"] for row in rows], [False])

    def test_the_reason_names_each_refused_override_in_its_category(self) -> None:
        reasons = override_trust.failures(self.refused())
        self.assertEqual(
            [(entry["reason"], entry["category"], entry["count"]) for entry in reasons],
            [("override_trust_differs", "autopkg-overrides", 1)],
        )
        self.assertIn("Fixture.install", reasons[0]["text"])

    def test_unknown_is_a_row_that_blocks_nothing(self) -> None:
        self.override(self.full_trust())
        os.remove(self.parent)
        rows = override_trust.resolve(override_trust.survey([self.overrides]))
        self.assertEqual(
            [(row["title_key"], row["blocks_light"]) for row in rows],
            [(override_trust.UNKNOWN_KEY, False)],
        )
        self.assertNotIn("retrust_command", rows[0]["items"][0], "nothing measured to accept")


class EveryRowThatRunsItSaysItFails(Case):
    def setUp(self) -> None:
        super().setUp()
        self.override(self.full_trust())
        write(self.parent, "v2")
        self.verdicts = override_trust.survey([self.overrides])

    def marked(self, command: str, item_command: str = "") -> bool:
        row: Dict[str, Any] = {
            "title_key": "pkg-receipts.behind-installable",
            "command": command,
            "command_note": "Read it.",
            "items": [{"command": item_command}] if item_command else [],
        }
        override_trust.mark_refused([row], self.verdicts)
        return str(row["command_note"]).startswith(override_trust.REFUSED_NOTE_LEAD)

    def test_each_name_autopkg_resolves_it_by_is_marked(self) -> None:
        for command in (
            "autopkg run local.fixture.install",
            "autopkg run -vv --check Fixture.install",
            "open -t x && /usr/local/bin/autopkg run -v Fixture.install.recipe",
            "autopkg run --pkg /tmp/kept.pkg "
            + os.path.join(self.overrides, "Fixture.install.recipe"),
        ):
            with self.subTest(command=command):
                self.assertTrue(self.marked("", command))

    def test_other_commands_are_not_marked(self) -> None:
        for command in (
            "autopkg run Other.install",
            "autopkg verify-trust-info -vv local.fixture.install",
            "autopkg run Other.install && echo Fixture.install",
            "echo autopkg run local.fixture.install'",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.marked(command))

    def test_marking_twice_adds_one_note(self) -> None:
        row: Dict[str, Any] = {"command": "autopkg run Fixture.install", "command_note": "x"}
        override_trust.mark_refused([row], self.verdicts)
        once = row["command_note"]
        override_trust.mark_refused([row], self.verdicts)
        self.assertEqual(row["command_note"], once)
        self.assertTrue(once.endswith(" x"))

    def test_nothing_is_marked_once_it_matches_again(self) -> None:
        write(self.parent, "v1")
        self.verdicts = override_trust.survey([self.overrides])
        self.assertFalse(self.marked("autopkg run local.fixture.install"))


class InTheReport(unittest.TestCase):
    """The report, a re-check and the light's reason, end to end in a scene."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="dt-override-trust-scene-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.scene = Scene(self.root)
        self.parent = write(os.path.join(self.root, "repo", "Fixture.install.recipe"), "v1")
        # `local.install.Fixture` is the identifier the pkg-receipts scenario's rows run.
        self.override = write_override(
            self.scene.overrides,
            "Fixture.install",
            "local.install.Fixture",
            trusted(parent_recipes={PARENT_ID: self.parent}),
        )
        write(self.parent, "v2")

    def build(self) -> None:
        self.scene.recipe_map([])
        self.scene.fail("thirdparty", failure("override_trust_differs", "autopkg-overrides", 1))
        SCENARIOS["pkg-receipts"].build(self.scene)

    def test_the_row_blocks_and_the_install_row_says_its_command_fails(self) -> None:
        with self.scene.isolated():
            self.build()
            trust = self.scene.rows("autopkg-overrides")
            self.assertEqual([row["title_key"] for row in trust], [override_trust.DIFFERS_KEY])
            self.assertTrue(trust[0]["blocks_light"])
            receipts = self.scene.rows("pkg-receipts")
            self.assertTrue(receipts)
            for row in receipts:
                self.assertTrue(
                    row["command_note"].startswith(override_trust.REFUSED_NOTE_LEAD), row
                )
            # A re-check of the install row merges rows that keep the note.
            self.scene.recheck("pkg-receipts")
            for row in self.scene.rows("pkg-receipts"):
                self.assertTrue(row["command_note"].startswith(override_trust.REFUSED_NOTE_LEAD))

    def test_retrusting_clears_the_row_and_closes_the_reason(self) -> None:
        with self.scene.isolated():
            self.build()
            code, outcome, output = self.scene.recheck("autopkg-overrides")
            self.assertEqual((code, outcome["outcome"]), (1, resolutions.RECHECK_OPEN), output)
            self.assertIn("override_trust_differs", self.reasons())
            # What `autopkg update-trust-info` writes: the hash of the parent as it is now.
            write_override(
                self.scene.overrides,
                "Fixture.install",
                "local.install.Fixture",
                trusted(parent_recipes={PARENT_ID: self.parent}),
            )
            code, outcome, output = self.scene.recheck("autopkg-overrides")
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertEqual(self.scene.rows("autopkg-overrides"), [])
            self.assertNotIn("override_trust_differs", self.reasons())

    def reasons(self) -> List[str]:
        return [entry["reason"] for entry in self.scene.light("thirdparty").get("failures", [])]


def munki_list(items: Set[str], read: bool = True) -> override_munki.MunkiList:
    """The items as given even when unread, so a test sees that `read` alone decides."""
    return {"read": read, "items": items, "detail": "" if read else "unread"}


def write_munki_override(directory: str, name: str, trust: Dict[str, Any]) -> str:
    """A `santa.munki`-shaped override: NAME, and a pkginfo name that refers to it."""
    recipe = {
        "Identifier": "local.munki." + name,
        "ParentRecipe": PARENT_ID,
        "Input": {"NAME": name, "pkginfo": {"name": "%NAME%"}},
        "ParentRecipeTrustInfo": trust,
    }
    path = os.path.join(directory, name + ".munki.recipe")
    with open(path, "wb") as handle:
        plistlib.dump(recipe, handle)
    return path


class AnOverrideMunkiManagesAsksForNothing(Case):
    """Decision *An override of a product munki manages on this Mac asks for nothing*."""

    def setUp(self) -> None:
        super().setUp()
        self.santa = write_munki_override(
            self.overrides, "santa", trusted(parent_recipes={PARENT_ID: self.parent})
        )
        write(self.parent, "v2")
        self.verdicts = override_trust.survey([self.overrides])

    def test_a_munki_managed_override_produces_no_failure_and_no_row(self) -> None:
        self.assertEqual([v["state"] for v in self.verdicts], [override_trust.STATE_DIFFERS])
        kept, skipped = override_munki.split(self.verdicts, munki_list({"santa", "SantaFAA"}))
        self.assertEqual(kept, [])
        self.assertEqual([entry["item"] for entry in skipped], ["santa"])
        self.assertEqual(override_trust.failures(kept), [])
        self.assertEqual(override_trust.resolve(kept), [])
        # Named in no count: neither compared, nor refused, nor passing.
        self.assertEqual(
            override_trust.describe(kept)[0],
            "override trust: 0 compared by hash, 0 autopkg refuses, 0 not compared, "
            "0 without trust info",
        )
        self.assertEqual(
            override_munki.note(skipped, munki_list({"santa"})),
            "1 override skipped: santa (santa.munki) is managed by munki on this Mac",
        )

    def test_an_unread_munki_list_skips_nothing_and_says_so(self) -> None:
        unread = munki_list({"santa"}, read=False)
        kept, skipped = override_munki.split(self.verdicts, unread)
        self.assertEqual((kept, skipped), (self.verdicts, []))
        self.assertEqual(len(override_trust.failures(kept)), 1)
        note = override_munki.note(skipped, unread)
        self.assertIn("could not be read (unread)", note)
        rows = override_trust.resolve(kept, note=note)
        self.assertIn("Munki's managed list could not be read", rows[0]["detail"])

    def test_an_unmapped_override_is_unaffected(self) -> None:
        for items in ({"Santa"}, {"santactl"}, {"other"}):
            with self.subTest(items=items):
                kept, skipped = override_munki.split(self.verdicts, munki_list(items))
                self.assertEqual((kept, skipped), (self.verdicts, []))
                self.assertEqual(override_munki.note(skipped, munki_list(items)), "")

    def test_an_unfilled_reference_is_no_name(self) -> None:
        with open(self.santa, "rb") as handle:
            recipe = plistlib.load(handle)
        recipe["Input"] = {"pkginfo": {"name": "%NAME%"}}
        with open(self.santa, "wb") as handle:
            plistlib.dump(recipe, handle)
        self.assertEqual(override_munki.product_names(self.santa), [])

    def test_the_parent_name_is_read_from_the_recorded_parent(self) -> None:
        with open(self.parent, "wb") as handle:
            plistlib.dump({"Identifier": PARENT_ID, "Input": {"NAME": "santa"}}, handle)
        path = write_override(
            self.overrides,
            "Other.munki",
            "local.other",
            trusted(parent_recipes={PARENT_ID: self.parent}),
        )
        self.assertEqual(override_munki.product_names(path), ["santa"])

    def test_a_mine_item_and_an_unread_reading_are_not_skipped(self) -> None:
        packages = [{"manager": team_managed.MUNKI, "name": "santa"}]
        read = {team_managed.MUNKI: {"read": True, "detail": "1 item"}}
        self.assertEqual(override_munki.from_survey(packages, read, set())["items"], {"santa"})
        self.assertEqual(override_munki.from_survey(packages, read, {"santa"})["items"], set())
        unread = {team_managed.MUNKI: {"read": False, "detail": "report did not read"}}
        self.assertEqual(
            override_munki.from_survey(packages, unread, set()),
            {"read": False, "items": set(), "detail": "report did not read"},
        )


class InTheReportMunkiSkip(unittest.TestCase):
    """A report build and a re-check read the munki list light 3 published."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="dt-override-munki-scene-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.scene = Scene(self.root)
        self.parent = write(os.path.join(self.root, "repo", "santa.munki.recipe"), "v1")
        write_munki_override(
            self.scene.overrides, "santa", trusted(parent_recipes={PARENT_ID: self.parent})
        )
        write(self.parent, "v2")

    def publish(self, read: bool) -> None:
        error = artifacts.publish(
            os.path.join(os.path.dirname(self.scene.status_path), team_managed.RECORDS_NAME),
            team_managed.RECORDS_SCHEMA,
            {
                "packages": [{"package": "munki:santa", "manager": "munki", "name": "santa"}],
                "readings": {"munki": {"read": read, "detail": "1 item in munki's report"}},
            },
        )
        self.assertEqual(error, "")

    def test_managed_there_is_no_trust_row_and_a_recheck_clears(self) -> None:
        with self.scene.isolated():
            self.publish(read=True)
            self.scene.recipe_map([])
            self.scene.fail("thirdparty", failure("override_trust_differs", "autopkg-overrides"))
            self.scene.publish_light_view()
            self.assertEqual(self.scene.rows("autopkg-overrides"), [])
            code, outcome, output = self.scene.recheck("autopkg-overrides")
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)

    def test_no_published_list_keeps_the_row_and_says_why(self) -> None:
        for read in (None, False):
            with self.subTest(read=read), self.scene.isolated():
                if read is not None:
                    self.publish(read=read)
                self.scene.recipe_map([])
                self.scene.publish_light_view()
                rows = self.scene.rows("autopkg-overrides")
                self.assertEqual([row["title_key"] for row in rows], [override_trust.DIFFERS_KEY])
                self.assertIn("could not be read", rows[0]["detail"])


if __name__ == "__main__":
    unittest.main()
