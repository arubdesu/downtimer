"""Snoozes: a finding set aside passes its light for a while, says so, and never by silence.

- S1: snoozing every blocking finding behind a reason passes the light, the reason stays listed
  and marked, and the light counts it.
- S2: an expired snooze restores the failure on the next application.
- S3: changed evidence - a renamed item, a different item set - voids the snooze.
- S4: a snoozed optional finding is marked and changes no verdict.
- S5: an unreadable snooze file snoozes nothing and the report says why.
- S6: through the command and a light's publish, end to end, in a scratch support directory.
"""

import copy
import datetime
import os
import shutil
import tempfile
import unittest
from typing import Any, Dict, List

import artifacts
import recheck_scenes
import resolutions
import snoozes
from recheck_scenes import Scene, failure

NOW = datetime.datetime(2026, 12, 12, 12, 0, 0, tzinfo=datetime.timezone.utc)


def row(
    category: str, title: str, items: List[Dict[str, str]], blocks: bool, light: str = "git"
) -> Dict[str, Any]:
    return {
        "category": category,
        "title": title,
        "light": light,
        "blocks_light": blocks,
        "items": items,
    }


def documents() -> Dict[str, Dict[str, Any]]:
    """A git light failing for one reason backed by one blocking row, and one optional row."""
    reason = dict(failure("dirty_repos", "git-repos"))
    status = {
        "schema": 1,
        "all_pass": False,
        "lights": [
            {"key": "git", "passed": False, "summary": reason["text"], "failures": [reason]},
            {"key": "apple", "passed": True, "summary": "fine", "failures": []},
        ],
    }
    report = {
        "schema": 1,
        "resolutions": [
            row(
                "git-repos",
                "2 repo(s) with uncommitted changes",
                [{"name": "alpha", "path": "/r/alpha"}, {"name": "beta", "path": "/r/beta"}],
                True,
            ),
            row(
                "reference-clones",
                "1 reference clone(s) with full history",
                [{"name": "linux", "path": "/r/linux"}],
                False,
            ),
        ],
    }
    return {"status": status, "report": report}


def record_for(report_row: Dict[str, Any], period: str = "1d", **item: str) -> Dict[str, Any]:
    made, error = snoozes.new_record(
        report_row, item.get("name", ""), item.get("path", ""), period, NOW
    )
    assert not error, error
    return made


def light(status: Dict[str, Any], key: str) -> Dict[str, Any]:
    return next(entry for entry in status["lights"] if entry["key"] == key)


class ApplyTests(unittest.TestCase):
    def test_s1_a_snoozed_reason_passes_its_light_and_is_counted_not_deleted(self) -> None:
        docs = documents()
        records = [record_for(docs["report"]["resolutions"][0])]
        snoozes.apply(docs["status"], docs["report"], records, "", NOW)
        git = light(docs["status"], "git")
        self.assertTrue(git["passed"])
        self.assertEqual(git["snoozed"], 1)
        self.assertEqual([reason["reason"] for reason in git["failures"]], ["dirty_repos"])
        self.assertIs(git["failures"][0]["snoozed"], True)
        self.assertEqual(git["failures"][0]["snoozed_until_utc"], "2026-12-13T12:00:00Z")
        self.assertTrue(git["summary"].startswith("snoozed: "))
        self.assertTrue(docs["status"]["all_pass"])
        self.assertEqual(docs["report"]["snoozes"][0]["state"], snoozes.STATE_ACTIVE)

    def test_a_snoozed_light_keeps_its_caveat_in_the_summary(self) -> None:
        # What the light could not verify is no reason a snooze covers: a summary rewritten from
        # the reasons alone said `snoozed: ...` and dropped it.
        docs = documents()
        git = light(docs["status"], "git")
        git["caveat"] = "compared with a cached SOFA feed (verified 36h ago)"
        git["summary"] += "; " + git["caveat"]
        snoozes.apply(
            docs["status"], docs["report"], [record_for(docs["report"]["resolutions"][0])], "", NOW
        )
        self.assertTrue(git["summary"].startswith("snoozed: "))
        self.assertTrue(git["summary"].endswith("; " + git["caveat"]), git["summary"])

    def test_a_snoozed_light_still_names_the_tool_it_ran_without(self) -> None:
        docs = documents()
        git = light(docs["status"], "git")
        git["coverage"] = [
            {"tool": "autopkg", "tool_state": "missing", "blocks": False, "unseen_text": "x"}
        ]
        snoozes.apply(
            docs["status"], docs["report"], [record_for(docs["report"]["resolutions"][0])], "", NOW
        )
        self.assertTrue(
            git["summary"].startswith("Partly checked: AutoPkg missing. snoozed: "), git["summary"]
        )

    def test_s1_a_light_with_another_open_reason_keeps_failing(self) -> None:
        docs = documents()
        git = light(docs["status"], "git")
        git["failures"].append(dict(failure(recheck_scenes.UNCLOSABLE)))
        snoozes.apply(
            docs["status"], docs["report"], [record_for(docs["report"]["resolutions"][0])], "", NOW
        )
        self.assertFalse(git["passed"])
        self.assertEqual(git["snoozed"], 1)
        # A reason no row can close is never snoozed, so it alone keeps the light failing.
        self.assertIs(git["failures"][1]["snoozed"], False)

    def test_s1_every_item_snoozed_one_by_one_snoozes_the_finding(self) -> None:
        docs = documents()
        blocking = docs["report"]["resolutions"][0]
        alpha = record_for(blocking, name="alpha", path="/r/alpha")
        snoozes.apply(docs["status"], docs["report"], [alpha], "", NOW)
        self.assertNotIn("snoozed", blocking, "one of two items is not the finding")
        self.assertFalse(light(docs["status"], "git")["passed"])
        beta = record_for(blocking, period="evidence", name="beta", path="/r/beta")
        snoozes.apply(docs["status"], docs["report"], [alpha, beta], "", NOW)
        self.assertIs(blocking["snoozed"], True)
        # The first end of the two, since that is when part of it comes back.
        self.assertEqual(blocking["snoozed_until_utc"], alpha["until_utc"])
        self.assertTrue(light(docs["status"], "git")["passed"])

    def test_s2_an_expired_snooze_restores_the_failure(self) -> None:
        docs = documents()
        records = [record_for(docs["report"]["resolutions"][0])]
        snoozes.apply(docs["status"], docs["report"], records, "", NOW)
        self.assertTrue(light(docs["status"], "git")["passed"])
        later = NOW + datetime.timedelta(hours=25)
        snoozes.apply(docs["status"], docs["report"], records, "", later)
        git = light(docs["status"], "git")
        self.assertFalse(git["passed"])
        self.assertEqual(git["snoozed"], 0)
        self.assertNotIn("snoozed", docs["report"]["resolutions"][0])
        self.assertFalse(git["summary"].startswith("snoozed"))
        self.assertEqual(docs["report"]["snoozes"][0]["state"], snoozes.STATE_EXPIRED)

    def test_s3_a_renamed_item_voids_a_finding_snooze(self) -> None:
        docs = documents()
        records = [record_for(docs["report"]["resolutions"][0], period="evidence")]
        # The same finding on the next pass, one of its items at a new version.
        docs["report"]["resolutions"][0]["items"][1]["name"] = "beta 2.0 -> 2.1"
        snoozes.apply(docs["status"], docs["report"], records, "", NOW)
        self.assertFalse(light(docs["status"], "git")["passed"])
        self.assertEqual(docs["report"]["snoozes"][0]["state"], snoozes.STATE_EVIDENCE_CHANGED)

    def test_s3_a_different_item_set_voids_a_finding_snooze(self) -> None:
        docs = documents()
        records = [record_for(docs["report"]["resolutions"][0], period="evidence")]
        blocking = docs["report"]["resolutions"][0]
        blocking["items"].append({"name": "gamma", "path": "/r/gamma"})
        blocking["title"] = "3 repo(s) with uncommitted changes"
        snoozes.apply(docs["status"], docs["report"], records, "", NOW)
        self.assertFalse(light(docs["status"], "git")["passed"])
        self.assertEqual(docs["report"]["snoozes"][0]["state"], snoozes.STATE_EVIDENCE_CHANGED)

    def test_s3_a_renamed_item_voids_an_item_snooze(self) -> None:
        docs = documents()
        blocking = docs["report"]["resolutions"][0]
        records = [record_for(blocking, name="beta", path="/r/beta")]
        blocking["items"][1]["name"] = "beta 2.0 -> 2.1"
        snoozes.apply(docs["status"], docs["report"], records, "", NOW)
        self.assertNotIn("snoozed_items", blocking)
        self.assertEqual(docs["report"]["snoozes"][0]["state"], snoozes.STATE_EVIDENCE_CHANGED)

    def test_s4_a_snoozed_optional_finding_is_hidden_only(self) -> None:
        docs = documents()
        before = copy.deepcopy(docs["status"])
        optional = docs["report"]["resolutions"][1]
        snoozes.apply(docs["status"], docs["report"], [record_for(optional)], "", NOW)
        self.assertIs(optional["snoozed"], True)
        git = light(docs["status"], "git")
        self.assertFalse(git["passed"], "an optional row fails nothing, so it passes nothing")
        self.assertEqual(git["snoozed"], 0)
        self.assertEqual(git["summary"], light(before, "git")["summary"])
        self.assertTrue(light(docs["status"], "apple")["passed"])
        self.assertNotIn("snoozed", light(docs["status"], "apple"))

    def test_s5_an_unreadable_snooze_file_snoozes_nothing(self) -> None:
        directory = tempfile.mkdtemp(prefix="downtimer-snoozes-")
        self.addCleanup(shutil.rmtree, directory, True)
        path = os.path.join(directory, snoozes.SNOOZES_FILENAME)
        with open(path, "w") as handle:
            handle.write('{"schema": 1, "snoozes": [')
        records, error = snoozes.read_records(path)
        self.assertEqual(records, [])
        self.assertTrue(error, "a torn file must arrive as an error, not as no snoozes")
        docs = documents()
        # The records a reader that ignored the error might have kept are still not applied.
        kept = [record_for(docs["report"]["resolutions"][0])]
        snoozes.apply(docs["status"], docs["report"], kept, error, NOW)
        self.assertFalse(light(docs["status"], "git")["passed"])
        self.assertEqual(docs["report"]["snooze_error"], error)
        self.assertEqual(docs["report"]["snoozes"], [])

    def test_s5_no_file_is_no_snoozes_and_no_error(self) -> None:
        records, error = snoozes.read_records("/nonexistent/downtimer/snoozes.json")
        self.assertEqual((records, error), ([], ""))


class EndToEndTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-snooze-scene-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def snooze(self, scene: Scene, category: str, period: str = "1d") -> int:
        title = scene.rows(category)[0]["title"]
        return snoozes.main(
            [
                "--status",
                scene.status_path,
                "--config",
                os.path.join(self.root, "config.json"),
                "--category",
                category,
                "--title",
                title,
                "--period",
                period,
            ]
        )

    def test_s6_the_command_snoozes_and_the_next_publish_keeps_it(self) -> None:
        scene = Scene(os.path.join(self.root, "dependencies"))
        with scene.isolated():
            recheck_scenes.SCENARIOS["dependencies"].build(scene)
            self.assertFalse(scene.light("git")["passed"])
            self.assertEqual(self.snooze(scene, "dependencies"), 0)
            git = scene.light("git")
            self.assertTrue(git["passed"])
            self.assertEqual(git["snoozed"], 1)
            # A light's next publish rebuilds the report from scratch; the snooze still covers it.
            scene.publish_light_view()
            self.assertTrue(scene.light("git")["passed"])
            self.assertIs(scene.rows("dependencies")[0]["snoozed"], True)
            # Cancelled, the reason counts again at once.
            payload, error = artifacts.load(
                os.path.join(scene.support, snoozes.SNOOZES_FILENAME), snoozes.SNOOZES_SCHEMA
            )
            self.assertFalse(error, error)
            snooze_id = payload["snoozes"][0]["id"]
            code = snoozes.main(["--status", scene.status_path, "--cancel", snooze_id])
            self.assertEqual(code, 0)
            self.assertFalse(scene.light("git")["passed"])

    def test_s6_a_snoozed_apple_update_keeps_its_row_on_the_next_pass(self) -> None:
        # The Apple updates row exists only while light 1 fails for it. Read off `passed`, a
        # snooze would delete the row it covers on the next pass and the light would fail again.
        scene = Scene(os.path.join(self.root, "apple"))
        with scene.isolated():
            scene.fail("apple", failure("apple_updates_offered", "apple-updates"))
            scene.publish_light_view()
            self.assertEqual(self.snooze(scene, "apple-updates", "evidence"), 0)
            self.assertTrue(scene.light("apple")["passed"])
            scene.lights["apple"] = scene.light("apple")
            scene.publish_light_view()
            self.assertEqual(len(scene.rows("apple-updates")), 1)
            self.assertTrue(scene.light("apple")["passed"])

    def test_s6_an_unreadable_snooze_file_is_not_overwritten(self) -> None:
        scene = Scene(os.path.join(self.root, "torn"))
        with scene.isolated():
            recheck_scenes.SCENARIOS["dependencies"].build(scene)
            path = os.path.join(scene.support, snoozes.SNOOZES_FILENAME)
            with open(path, "w") as handle:
                handle.write("not json")
            self.assertEqual(self.snooze(scene, "dependencies"), snoozes.EXIT_UNREADABLE)
            with open(path) as handle:
                self.assertEqual(handle.read(), "not json")
            scene.publish_light_view()
            self.assertFalse(scene.light("git")["passed"])
            payload, _ = artifacts.load(scene.report_path, resolutions.RESOLUTIONS_SCHEMA)
            self.assertTrue(payload["snooze_error"])


if __name__ == "__main__":
    unittest.main()
