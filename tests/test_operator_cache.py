"""autopkg's own cache over its threshold: what is measured, what is handed over, what is unknown.

Fixtures only: a cache folder per test, sized by the bytes written into it. Nothing reads the
host's cache: the survey is handed its root, and the report is built inside a scene.
"""

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, Generator, List, Sequence, Set

import operator_cache
import override_download
import recheck_scenes
import resolutions

MB = 10**6


class CacheCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-operator-cache-")
        self.addCleanup(shutil.rmtree, self.root)
        self.cache = os.path.join(self.root, "Cache")
        os.makedirs(self.cache)
        # Fixtures are megabytes, so the 100 MB line floor is scaled to 1 MB with them; the
        # floor's own tests set it where they need it.
        floor = unittest.mock.patch.object(operator_cache, "LISTED_FLOOR_BYTES", MB)
        floor.start()
        self.addCleanup(floor.stop)

    def file(self, relative: str, size: int) -> str:
        path = os.path.join(self.cache, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"x" * size)
        return path

    def surveyed(self, threshold: int, protected: Sequence[str] = ()) -> operator_cache.Survey:
        return operator_cache.survey(self.cache, threshold, set(protected))


class MeasureTests(CacheCase):
    def test_the_total_counts_every_file_at_any_depth_and_follows_no_link(self) -> None:
        self.file("com.example.A/A-1.pkg", 3 * MB)
        self.file("com.example.A/downloads/A.dmg", 2 * MB)
        self.file("com.example.B/payload/deep/file", 1 * MB)
        self.file("RecipeIndex.json", 100)
        os.symlink("/usr/bin", os.path.join(self.cache, "link"))
        found = self.surveyed(1)
        link_bytes = os.lstat(os.path.join(self.cache, "link")).st_size
        self.assertEqual(found["total_bytes"], 6 * MB + 100 + link_bytes)
        self.assertEqual((found["unread"], found["not_looked"]), ([], ""))

    def test_a_missing_cache_is_measured_as_empty(self) -> None:
        found = operator_cache.survey(os.path.join(self.root, "absent"), 1, set())
        self.assertEqual((found["total_bytes"], operator_cache.measured(found)), (0, ""))

    def test_a_threshold_of_zero_walks_nothing_and_asks_nothing(self) -> None:
        self.file("com.example.A/A-1.pkg", 3 * MB)
        self.assertEqual(operator_cache.resolve(self.surveyed(0)), [])


class ThresholdTests(CacheCase):
    def test_under_the_threshold_there_is_no_row(self) -> None:
        self.file("com.example.A/A-1.pkg", 1 * MB)
        self.assertEqual(operator_cache.resolve(self.surveyed(2 * MB)), [])

    def test_over_it_each_recipe_is_cleared_alone_largest_first_then_everything(self) -> None:
        self.file("local.install.Small/S-1.pkg", 2 * MB)
        self.file("local.install.ChatGPT/ChatGPT-1.pkg", 3 * MB)
        self.file("local.audit.Tiny/receipts/r.plist", 100)
        rows = operator_cache.resolve(self.surveyed(2 * MB))
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertFalse(row["blocks_light"])
        self.assertEqual(row["category"], operator_cache.CATEGORY)
        # A list comprehension of each item's command, split the way the shell will split it.
        self.assertEqual(
            [shlex.split(entry["command"]) for entry in row["items"]],
            [
                ["autopkg", "clear-cache", "local.install.ChatGPT"],
                ["autopkg", "clear-cache", "local.install.Small"],
                ["autopkg", "clear-cache", "--dry-run", "all"],
                ["autopkg", "clear-cache", "all"],
            ],
        )
        # Named for the product and as a cache, so nobody reads it as removing the app.
        self.assertTrue(row["items"][0]["name"].startswith("ChatGPT Cache: 3.0 MB"))
        self.assertEqual(row["items"][0]["path"], os.path.join(self.cache, "local.install.ChatGPT"))
        self.assertTrue(row["title"].startswith("4 lines"), row["title"])

    def test_the_heading_says_how_far_over_in_the_thresholds_unit(self) -> None:
        self.file("local.install.Big/B-1.pkg", 3 * MB)
        self.file("local.install.Small/S-1.pkg", 250_000)
        row = operator_cache.resolve(self.surveyed(2 * MB))[0]
        self.assertIn("1.25 MB over its 2.0 MB threshold", row["title"])
        self.assertIn("contains 3.2 MB, 1.25 MB over the 2.0 MB threshold", row["detail"])

    def test_one_line_is_singular_and_the_matched_form_is_the_same_at_every_count(self) -> None:
        self.file("local.install.Big/B-1.pkg", 3 * MB)
        held = self.file("local.install.Held/H-1.pkg", 2 * MB)
        # Something held withdraws both whole-cache lines, which leaves Big's line alone.
        one = operator_cache.resolve(self.surveyed(2 * MB, [held]))[0]
        two = operator_cache.resolve(self.surveyed(2 * MB))[0]
        self.assertTrue(one["title"].startswith("1 line clear"), one["title"])
        self.assertTrue(two["title"].startswith("4 lines clear"), two["title"])
        # The window identifies a finding by its key, the same at every count.
        self.assertEqual({row["title_key"] for row in (one, two)}, {"autopkg-cache.over-threshold"})

    def test_the_masked_heading_keeps_its_shape_as_the_amount_crosses_a_unit(self) -> None:
        threshold = 2 * 10**9
        # The digits masked, as the window and snoozes identify a finding by its heading.
        shapes = {
            re.sub(r"[0-9]+", "#", operator_cache.over_text(total, threshold))
            for total in (threshold + 1_200_000_000, threshold + 900_000_000, threshold + 40_000)
        }
        self.assertEqual(shapes, {"#.# GB"})

    def test_a_product_is_named_without_its_recipe_type(self) -> None:
        self.assertEqual(operator_cache.product_name("local.install.ChatGPT"), "ChatGPT")
        self.assertEqual(
            operator_cache.product_name("com.github.autopkg.arubdesu-recipes.applegit.pkg"),
            "com.github.autopkg.arubdesu-recipes.applegit.pkg",
        )
        self.assertEqual(operator_cache.product_name("com.github.smithjw.pkg.Zed"), "Zed")

    def test_an_unread_entry_under_the_threshold_is_unknown_not_small(self) -> None:
        self.file("com.example.A/A-1.pkg", 1 * MB)
        locked = os.path.join(self.cache, "com.example.Locked")
        os.makedirs(os.path.join(locked, "inner"))
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, stat.S_IRWXU)
        found = self.surveyed(2 * MB)
        self.assertIn("com.example.Locked", operator_cache.measured(found))
        rows = operator_cache.resolve(found)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["actionable"])
        self.assertEqual(rows[0]["command"], "")

    def test_an_unread_entry_over_the_threshold_still_reports_and_names_it(self) -> None:
        self.file("com.example.A/A-1.pkg", 3 * MB)
        locked = os.path.join(self.cache, "com.example.Locked")
        os.makedirs(os.path.join(locked, "inner"))
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, stat.S_IRWXU)
        found = self.surveyed(2 * MB)
        self.assertEqual(operator_cache.measured(found), "")
        row = operator_cache.resolve(found)[0]
        self.assertIn("com.example.Locked", row["detail"])
        self.assertIn("at least", row["detail"])

    def test_a_cache_that_does_not_list_is_not_looked_at(self) -> None:
        os.chmod(self.cache, 0)
        self.addCleanup(os.chmod, self.cache, stat.S_IRWXU)
        found = self.surveyed(1)
        self.assertTrue(found["not_looked"])
        title = operator_cache.resolve(found)[0]["title"]
        self.assertEqual(title, "AutoPkg's cache size was not measured")


class HeldTests(CacheCase):
    def test_a_folder_holding_a_package_another_row_hands_over_is_not_offered(self) -> None:
        package = self.file("local.install.Big/Big-5.pkg", 3 * MB)
        self.file("local.install.Other/O-1.pkg", 2 * MB)
        outside = os.path.join(self.root, "elsewhere.json")
        with open(outside, "w") as handle:
            handle.write("{}")
        found = self.surveyed(2 * MB, [package, outside, os.path.join(self.cache, "gone.json")])
        self.assertEqual(found["held"], [package])
        row = operator_cache.resolve(found)[0]
        commands = [entry["command"] for entry in row["items"]]
        # Only the other recipe: neither the held folder nor clear-all, which would take it too.
        self.assertEqual(commands, ["autopkg clear-cache local.install.Other"])
        self.assertIn("Not offered while something still reads from it", row["detail"])
        self.assertIn(package, row["detail"])

    def test_with_nothing_held_every_folder_and_everything_are_offered(self) -> None:
        self.file("com.example.A/A-1.pkg", 3 * MB)
        row = operator_cache.resolve(self.surveyed(2 * MB))[0]
        self.assertNotIn("Not offered", row["detail"])
        self.assertEqual(row["items"][-1]["command"], "autopkg clear-cache all")


class SceneTests(unittest.TestCase):
    """The report and the re-check, built the way a light builds them."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="dt-operator-cache-scene-")
        self.addCleanup(shutil.rmtree, self.directory)
        self.scene = recheck_scenes.Scene(os.path.join(self.directory, "scene"))
        # 1 MB, so a fixture of a few megabytes is over it, and the line floor scaled with it.
        self.scene.config["autopkg"]["operator_cache_threshold_gb"] = 0.001
        floor = unittest.mock.patch.object(operator_cache, "LISTED_FLOOR_BYTES", MB)
        floor.start()
        self.addCleanup(floor.stop)
        self.orphan = os.path.join(self.scene.operator_cache, "com.example.pkg.Orphan")
        os.makedirs(self.orphan)
        with open(os.path.join(self.orphan, "Orphan-1.pkg"), "wb") as handle:
            handle.write(b"x" * 2_000_000)

    def test_the_row_is_optional_and_a_recheck_clears_it_once_under_the_threshold(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            rows = scene.rows(operator_cache.CATEGORY)
            self.assertEqual(len(rows), 1)
            self.assertFalse(rows[0]["blocks_light"])
            self.assertEqual(rows[0]["walkthrough"], "clear-autopkg-cache")
            code, outcome, output = scene.recheck(operator_cache.CATEGORY)
            self.assertEqual((code, outcome["outcome"]), (1, resolutions.RECHECK_OPEN), output)
            shutil.rmtree(self.orphan)
            code, outcome, output = scene.recheck(operator_cache.CATEGORY)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertEqual(scene.rows(operator_cache.CATEGORY), [])

    def test_a_recheck_with_no_saved_walk_marks_the_category_examined(self) -> None:
        # The live walk is published with the rows, but `checked` kept the report's, which had
        # no walk to read: the sidebar showed the cleared category as never looked at.
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            os.remove(os.path.join(scene.support, operator_cache.SURVEY_NAME))
            self.assertIsNone(resolutions.publish(scene.status_path, scene.config))
            report_path = os.path.join(scene.support, resolutions.RESOLUTIONS_FILENAME)
            with open(report_path) as handle:
                self.assertNotIn(operator_cache.CATEGORY, json.load(handle)["checked"])
            shutil.rmtree(self.orphan)
            code, outcome, output = scene.recheck(operator_cache.CATEGORY)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            with open(report_path) as handle:
                self.assertIn(operator_cache.CATEGORY, json.load(handle)["checked"])

    def test_a_lines_recheck_answers_for_the_whole_row(self) -> None:
        second = os.path.join(self.scene.operator_cache, "com.example.pkg.Second")
        os.makedirs(second)
        with open(os.path.join(second, "Second-1.pkg"), "wb") as handle:
            handle.write(b"x" * 1_500_000)
        # 3 MB: the two folders, 3.5 MB together, are over it, and the second alone is under.
        self.scene.config["autopkg"]["operator_cache_threshold_gb"] = 0.003
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            paths = [entry["path"] for entry in scene.rows(operator_cache.CATEGORY)[0]["items"]]
            self.assertIn(second, paths)
            # With the orphan cleared, 1.5 MB is under the threshold, so re-checking the orphan's
            # line closes the whole row: the second folder's line and clear-all too.
            shutil.rmtree(self.orphan)
            code, outcome, output = scene.recheck(operator_cache.CATEGORY, self.orphan)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertEqual(scene.rows(operator_cache.CATEGORY), [])

    def test_a_cleared_line_answers_cleared_while_the_row_stays_over(self) -> None:
        second = os.path.join(self.scene.operator_cache, "com.example.pkg.Second")
        os.makedirs(second)
        with open(os.path.join(second, "Second-1.pkg"), "wb") as handle:
            handle.write(b"x" * 1_500_000)
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            shutil.rmtree(self.orphan)
            code, outcome, output = scene.recheck(operator_cache.CATEGORY, self.orphan)
            # The answer is the line's: it is gone, so cleared, with the row still open beside it.
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertIn("still open beside it", outcome["note"], output)
            paths = [entry["path"] for entry in scene.rows(operator_cache.CATEGORY)[0]["items"]]
            self.assertNotIn(self.orphan, paths)
            self.assertIn(second, paths)

    def test_the_summary_says_what_cleared_what_is_left_and_the_new_size(self) -> None:
        second = os.path.join(self.scene.operator_cache, "com.example.pkg.Second")
        os.makedirs(second)
        with open(os.path.join(second, "Second-1.pkg"), "wb") as handle:
            handle.write(b"x" * 1_500_000)
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            before = scene.rows(operator_cache.CATEGORY)[0]["items"]
            shutil.rmtree(self.orphan)
            code, outcome, output = scene.recheck(operator_cache.CATEGORY)
            left = scene.rows(operator_cache.CATEGORY)[0]["items"]
        # The orphan's line goes; the second folder's, the dry run and clear-all stay, and the
        # clear-all line's own name moves with the total, but not its path.
        self.assertEqual(len(before) - len(left), 1, output)
        self.assertEqual((outcome["items_cleared"], outcome["items_left"]), (1, len(left)))
        summary = outcome["summary"]
        self.assertTrue(summary.startswith("1 cleared, {} left.".format(len(left))), summary)
        self.assertIn("AutoPkg's cache is now 1.5 MB, 0.50 MB over its 1.0 MB threshold.", summary)
        for internal in (operator_cache.CATEGORY, "re-derived", "still open"):
            self.assertNotIn(internal, summary)
        self.assertIn(operator_cache.CATEGORY, outcome["note"], "the log keeps its account")

    def test_the_summary_says_the_cache_is_under_once_it_is(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            count = len(scene.rows(operator_cache.CATEGORY)[0]["items"])
            shutil.rmtree(self.orphan)
            _, outcome, output = scene.recheck(operator_cache.CATEGORY)
        self.assertEqual(
            outcome["summary"],
            "{} cleared, none left. AutoPkg's cache is now 0 bytes, under its 1.0 MB "
            "threshold.".format(count),
            output,
        )

    def test_a_recheck_that_did_not_look_counts_nothing(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            scene.config["autopkg"]["operator_cache_threshold_gb"] = 0
            _, outcome, output = scene.recheck(operator_cache.CATEGORY)
        self.assertEqual((outcome["items_cleared"], outcome["items_left"]), (-1, -1), output)
        self.assertNotIn("cleared", outcome["summary"])
        self.assertIn("nothing was verified", outcome["summary"])
        self.assertFalse(outcome["summary"].startswith(operator_cache.CATEGORY))

    def test_a_line_still_on_disk_answers_open(self) -> None:
        second = os.path.join(self.scene.operator_cache, "com.example.pkg.Second")
        os.makedirs(second)
        with open(os.path.join(second, "Second-1.pkg"), "wb") as handle:
            handle.write(b"x" * 1_500_000)
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            code, outcome, output = scene.recheck(operator_cache.CATEGORY, self.orphan)
            self.assertEqual((code, outcome["outcome"]), (1, resolutions.RECHECK_OPEN), output)

    def test_a_recheck_that_could_not_walk_the_cache_verifies_nothing(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            os.chmod(self.scene.operator_cache, 0)
            self.addCleanup(os.chmod, self.scene.operator_cache, stat.S_IRWXU)
            code, outcome, output = scene.recheck(operator_cache.CATEGORY)
            self.assertEqual(code, 2, output)
            self.assertIn("nothing was verified", output)
            self.assertEqual(len(scene.rows(operator_cache.CATEGORY)), 1)

    def test_a_recheck_with_the_threshold_off_verifies_nothing(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            scene.config["autopkg"]["operator_cache_threshold_gb"] = 0
            code, _, output = scene.recheck(operator_cache.CATEGORY)
            self.assertEqual(code, 2, output)

    def test_examined_only_when_the_total_was_measured(self) -> None:
        with self.scene.isolated() as scene:
            report = resolutions.build_report(scene.config, scene.status_path)
            # Light 3 has not walked it, and a report build walks nothing: unknown, not small.
            self.assertNotIn(operator_cache.CATEGORY, report["checked"])
            rows = [row for row in report["resolutions"] if row["category"] == "autopkg-cache"]
            self.assertEqual([row["title_key"] for row in rows], ["autopkg-cache.not-measured"])
            self.assertIn("has not walked it yet", rows[0]["detail"])
            resolutions.publish_operator_cache_survey(scene.config, scene.status_path)
            report = resolutions.build_report(scene.config, scene.status_path)
            self.assertIn(operator_cache.CATEGORY, report["checked"])
            scene.config["autopkg"]["operator_cache_threshold_gb"] = 0
            report = resolutions.build_report(scene.config, scene.status_path)
            self.assertNotIn(operator_cache.CATEGORY, report["checked"])


# A re-check of autopkg's cache, in a process with the stop handler, sent SIGTERM as its rows are
# being written after its walk was: argv is the daemon and tests directories and a scratch root.
SIGTERM_MID_RECHECK = """
import os, shutil, signal, sys, unittest.mock
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import child_usage, operator_cache, recheck_scenes, resolutions
root = sys.argv[3]
scene = recheck_scenes.Scene(os.path.join(root, "scene"))
scene.config["autopkg"]["operator_cache_threshold_gb"] = 0.001
orphan = os.path.join(scene.operator_cache, "com.example.pkg.Orphan")
os.makedirs(orphan)
with open(os.path.join(orphan, "Orphan-1.pkg"), "wb") as handle:
    handle.write(b"x" * 2_000_000)
with (
    unittest.mock.patch.object(operator_cache, "LISTED_FLOOR_BYTES", 1024 * 1024),
    scene.isolated(),
):
    scene.publish_light_view()
    with open(os.path.join(root, "support-path"), "w") as handle:
        handle.write(scene.support)
    shutil.rmtree(orphan)
    child_usage.stop_children_on_signals()
    real = resolutions.artifacts.publish

    def signaled(path, schema, payload):
        if os.path.basename(path) == resolutions.RESOLUTIONS_FILENAME:
            os.kill(os.getpid(), signal.SIGTERM)
        return real(path, schema, payload)

    with unittest.mock.patch.object(resolutions.artifacts, "publish", signaled):
        resolutions.recheck_with_evidence(
            operator_cache.CATEGORY, scene.config, scene.status_path
        )
"""
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))


class PublishedSurveyTests(unittest.TestCase):
    """A report build reads light 3's walk of autopkg's cache; it never walks the cache itself."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="dt-operator-cache-published-")
        self.addCleanup(shutil.rmtree, self.directory)
        self.scene = recheck_scenes.Scene(os.path.join(self.directory, "scene"))
        self.scene.config["autopkg"]["operator_cache_threshold_gb"] = 0.001
        floor = unittest.mock.patch.object(operator_cache, "LISTED_FLOOR_BYTES", MB)
        floor.start()
        self.addCleanup(floor.stop)
        orphan = os.path.join(self.scene.operator_cache, "com.example.pkg.Orphan")
        os.makedirs(orphan)
        with open(os.path.join(orphan, "Orphan-1.pkg"), "wb") as handle:
            handle.write(b"x" * 2_000_000)

    def test_a_report_build_walks_no_cache(self) -> None:
        with self.scene.isolated() as scene:
            resolutions.publish_operator_cache_survey(scene.config, scene.status_path)

            def refuse(path: str) -> None:
                raise AssertionError("a report build walked {}".format(path))

            with unittest.mock.patch.object(operator_cache, "entry_bytes", refuse):
                report = resolutions.build_report(scene.config, scene.status_path)
        rows = [row for row in report["resolutions"] if row["category"] == "autopkg-cache"]
        self.assertEqual([row["title_key"] for row in rows], ["autopkg-cache.over-threshold"])

    def test_an_unreadable_survey_is_unknown_not_small(self) -> None:
        with self.scene.isolated() as scene:
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            with open(path, "w") as handle:
                handle.write('{"schema": 99, "survey": {}}')
            report = resolutions.build_report(scene.config, scene.status_path)
        rows = [row for row in report["resolutions"] if row["category"] == "autopkg-cache"]
        self.assertEqual([row["title_key"] for row in rows], ["autopkg-cache.not-measured"])
        self.assertNotIn(operator_cache.CATEGORY, report["checked"])

    def test_a_package_built_after_the_walk_is_still_held(self) -> None:
        with self.scene.isolated() as scene:
            resolutions.publish_operator_cache_survey(scene.config, scene.status_path)
            package = os.path.join(scene.operator_cache, "com.example.pkg.Orphan", "Orphan-1.pkg")
            found = operator_cache.reported(
                scene.status_path, MB, lambda root: {package} if root else set()
            )
        self.assertEqual(found["held"], [package])
        self.assertEqual(found["folders"][0]["held"], [package])

    def survey_text(self, scene: recheck_scenes.Scene) -> str:
        with open(os.path.join(scene.support, operator_cache.SURVEY_NAME)) as handle:
            return handle.read()

    def cache_rows(self, scene: recheck_scenes.Scene) -> Sequence[str]:
        report = resolutions.build_report(scene.config, scene.status_path)
        # A list comprehension of the autopkg-cache rows' keys.
        return [
            row["title_key"]
            for row in report["resolutions"]
            if row["category"] == operator_cache.CATEGORY
        ]

    def test_an_older_walk_does_not_replace_a_newer_one(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            newer = self.survey_text(scene)
            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))
            # Light 3's walk started before the newer file was written: its start alone is
            # early, since the clock itself at 0 would make the newer walk one from the future.
            real_time = resolutions.time.time
            calls: List[float] = []

            def walk_started_early() -> float:
                calls.append(0.0)
                return 0.0 if len(calls) == 1 else real_time()

            with unittest.mock.patch.object(resolutions.time, "time", walk_started_early):
                self.assertEqual(
                    resolutions.publish_operator_cache_survey(scene.config, scene.status_path), ""
                )
            self.assertEqual(self.survey_text(scene), newer)

    def test_a_walk_that_started_earlier_does_not_block_a_later_one(self) -> None:
        # A re-check that started a minute before light 3's walk publishes while it runs: the
        # light's later walk, which no longer finds the orphan, is the newer measurement.
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            older = json.loads(self.survey_text(scene))[operator_cache.SURVEY_KEY]
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            real_survey = resolutions.operator_cache_survey

            def published_meanwhile(
                config: Dict[str, Any], status_path: str, derive: bool = True
            ) -> operator_cache.Survey:
                found = real_survey(config, status_path, derive)
                started = resolutions.time.time() - 60
                payload = {operator_cache.SURVEY_KEY: older, "walk_started_epoch": started}
                self.assertEqual(
                    resolutions.artifacts.publish(path, operator_cache.SURVEY_SCHEMA, payload), ""
                )
                return found

            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))
            with unittest.mock.patch.object(
                resolutions, "operator_cache_survey", published_meanwhile
            ):
                self.assertEqual(
                    resolutions.publish_operator_cache_survey(scene.config, scene.status_path), ""
                )
            self.assertNotIn("com.example.pkg.Orphan", self.survey_text(scene))

    def test_a_refused_recheck_publishes_no_walk(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            before = self.survey_text(scene)
            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))

            @contextlib.contextmanager
            def no_lock(status_path: str) -> Generator[str, None, None]:
                yield "no lock"

            with unittest.mock.patch.object(resolutions.artifacts, "state_lock", no_lock):
                result = resolutions.recheck_with_evidence(
                    operator_cache.CATEGORY, scene.config, scene.status_path
                )
            self.assertNotEqual(result["outcome"], resolutions.RECHECK_CLEARED)
            self.assertEqual(self.survey_text(scene), before)

    def test_a_recheck_whose_walk_did_not_publish_answers_unknown(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))
            with unittest.mock.patch.object(operator_cache, "publish", lambda *_: "disk full"):
                result = resolutions.recheck_with_evidence(
                    operator_cache.CATEGORY, scene.config, scene.status_path
                )
            self.assertNotEqual(result["outcome"], resolutions.RECHECK_CLEARED)
            self.assertIn("disk full", result["note"])
            self.assertEqual(len(scene.rows(operator_cache.CATEGORY)), 1)

    def test_a_walk_published_mid_recheck_means_measuring_again(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            walks = []
            real = resolutions.operator_cache_survey

            def walk_while_light_3_publishes(
                config: Any, status_path: str, derive: bool = True
            ) -> Any:
                walks.append(status_path)
                if len(walks) == 1:
                    resolutions.publish_operator_cache_survey(config, status_path)
                return real(config, status_path, derive)

            with unittest.mock.patch.object(
                resolutions, "operator_cache_survey", walk_while_light_3_publishes
            ):
                resolutions.recheck_with_evidence(
                    operator_cache.CATEGORY, scene.config, scene.status_path
                )
        # The first walk is light 3's own inside the fake, then two re-check attempts.
        self.assertEqual(len(walks), 3)

    def test_a_recheck_whose_rows_did_not_write_puts_the_walk_back(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            before = self.survey_text(scene)
            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))
            real = resolutions.artifacts.publish

            def refuse_the_report(path: str, schema: int, payload: Any) -> str:
                if os.path.basename(path) == resolutions.RESOLUTIONS_FILENAME:
                    return "disk full"
                return real(path, schema, payload)

            with unittest.mock.patch.object(resolutions.artifacts, "publish", refuse_the_report):
                result = resolutions.recheck_with_evidence(
                    operator_cache.CATEGORY, scene.config, scene.status_path
                )
            self.assertNotEqual(result["outcome"], resolutions.RECHECK_CLEARED)
            self.assertEqual(self.survey_text(scene), before)

    def test_a_walk_put_back_keeps_its_date(self) -> None:
        # A file written before walks were stamped is compared by its modification time
        # (`operator_cache.published_start`), so a new one would refuse that newer walk.
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))
            real = resolutions.artifacts.publish

            def refuse_the_report(path: str, schema: int, payload: Any) -> str:
                if os.path.basename(path) == resolutions.RESOLUTIONS_FILENAME:
                    return "disk full"
                return real(path, schema, payload)

            with unittest.mock.patch.object(resolutions.artifacts, "publish", refuse_the_report):
                resolutions.recheck_with_evidence(
                    operator_cache.CATEGORY, scene.config, scene.status_path
                )
            self.assertEqual(os.stat(path).st_mtime_ns, 1_700_000_000_000_000_000)

    def test_a_stop_signal_mid_commit_lands_the_walk_and_the_rows_together(self) -> None:
        # The handler ends the process without raising, so `undone_on_exception` never ran: the
        # signal is held across the two writes and delivered after them.
        root = os.path.join(self.directory, "signaled")
        os.makedirs(root)
        daemon = subprocess.run(
            [
                sys.executable,
                "-c",
                SIGTERM_MID_RECHECK,
                os.path.join(os.path.dirname(TESTS_DIR), "daemon"),
                TESTS_DIR,
                root,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(daemon.returncode, -signal.SIGTERM, daemon.stderr[-2000:])
        with open(os.path.join(root, "support-path")) as handle:
            support = handle.read()
        with open(os.path.join(support, operator_cache.SURVEY_NAME)) as handle:
            walk = handle.read()
        with open(os.path.join(support, resolutions.RESOLUTIONS_FILENAME)) as handle:
            report = json.load(handle)
        self.assertNotIn("Orphan", walk, "the re-check's walk was published")
        self.assertEqual(report.get("rechecked_category"), operator_cache.CATEGORY)

    def test_the_light_walks_without_deriving_what_a_report_build_derives_again(self) -> None:
        # Held paths and the overrides' folders are derived again by every report build
        # (`reported_operator_cache`), so light 3's walk taking them as well was spent twice.
        derived: List[str] = []

        def held(config: Any, status_path: str, cache_dir: str) -> Set[str]:
            derived.append("held")
            return set()

        def pins(config: Any) -> Dict[str, Any]:
            derived.append("pins")
            return {}

        with (
            self.scene.isolated() as scene,
            unittest.mock.patch.object(resolutions, "protected_cache_paths", held),
            unittest.mock.patch.object(resolutions, "cache_download_pins", pins),
        ):
            self.assertEqual(
                resolutions.publish_operator_cache_survey(scene.config, scene.status_path), ""
            )
        self.assertEqual(derived, [])

    def test_a_recheck_that_raises_puts_the_walk_back(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            before = self.survey_text(scene)
            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))
            real = resolutions.artifacts.publish

            def raise_on_the_report(path: str, schema: int, payload: Any) -> str:
                if os.path.basename(path) == resolutions.RESOLUTIONS_FILENAME:
                    raise KeyboardInterrupt
                return real(path, schema, payload)

            with (
                unittest.mock.patch.object(resolutions.artifacts, "publish", raise_on_the_report),
                self.assertRaises(KeyboardInterrupt),
            ):
                resolutions.recheck_with_evidence(
                    operator_cache.CATEGORY, scene.config, scene.status_path
                )
            self.assertEqual(self.survey_text(scene), before)

    def test_a_raise_after_the_report_landed_keeps_the_walk_with_it(self) -> None:
        # The rows without the removed folder are on disk; putting the old walk back beside them
        # brought the folder back at the next report build.
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            shutil.rmtree(os.path.join(scene.operator_cache, "com.example.pkg.Orphan"))

            def malformed_snooze(status_path: str) -> str:
                raise KeyError("until_utc")

            with (
                unittest.mock.patch.object(
                    resolutions.snoozes, "apply_published", malformed_snooze
                ),
                self.assertRaises(KeyError),
            ):
                resolutions.recheck_with_evidence(
                    operator_cache.CATEGORY, scene.config, scene.status_path
                )
            self.assertNotIn("com.example.pkg.Orphan", self.survey_text(scene))

    def test_a_recheck_matching_the_stored_walk_still_stamps_its_own_start(self) -> None:
        # Skipped, the stored walk kept its earlier start, so a light walk that started before
        # this re-check, from a cache with the folder still in it, could replace it.
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            asked = resolutions.time.time()
            resolutions.recheck_with_evidence(
                operator_cache.CATEGORY, scene.config, scene.status_path
            )
            self.assertGreaterEqual(operator_cache.published_start(scene.support), asked)

    def test_a_recheck_renews_the_date_of_an_old_matching_walk(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            with open(path) as handle:
                document = json.load(handle)
            document["generated_utc"] = "2020-01-01T00:00:00Z"
            with open(path, "w") as handle:
                json.dump(document, handle)
            # The cache is unchanged, so the walk matches and only its date is old.
            resolutions.recheck_with_evidence(
                operator_cache.CATEGORY, scene.config, scene.status_path
            )
            with open(path) as handle:
                renewed = json.load(handle)["generated_utc"]
        self.assertNotEqual(renewed, "2020-01-01T00:00:00Z")

    def test_a_walk_older_than_a_day_is_unknown(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            with open(path) as handle:
                document = json.load(handle)
            document["generated_utc"] = "2020-01-01T00:00:00Z"
            with open(path, "w") as handle:
                json.dump(document, handle)
            self.assertEqual(self.cache_rows(scene), ["autopkg-cache.not-measured"])

    def test_a_walk_that_started_over_a_day_ago_is_unknown_however_late_it_wrote(self) -> None:
        # A walk that took hours read as fresh until a day after it finished, so what it found in
        # its first folders was older than the limit says.
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            with open(path) as handle:
                document = json.load(handle)
            document[operator_cache.STARTED_KEY] = (
                time.time() - operator_cache.SURVEY_MAX_AGE_SECONDS - 3600
            )
            with open(path, "w") as handle:
                json.dump(document, handle)
            self.assertEqual(self.cache_rows(scene), ["autopkg-cache.not-measured"])

    def test_a_walk_dated_in_the_future_is_unknown_and_wins_nothing(self) -> None:
        # After the clock moved back: read as fresh, and its start refused every later walk.
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            with open(path) as handle:
                document = json.load(handle)
            document["generated_utc"] = "2099-01-01T00:00:00Z"
            document[operator_cache.STARTED_KEY] = 4_070_908_800.0
            with open(path, "w") as handle:
                json.dump(document, handle)
            self.assertEqual(self.cache_rows(scene), ["autopkg-cache.not-measured"])
            self.assertEqual(operator_cache.published_start(scene.support), 0.0)

    def test_a_walk_of_another_cache_folder_is_unknown(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            with unittest.mock.patch.object(
                resolutions, "operator_autopkg_cache", lambda: os.path.join(self.directory, "new")
            ):
                rows = self.cache_rows(scene)
        self.assertEqual(rows, ["autopkg-cache.not-measured"])

    def test_a_cache_link_pointed_at_another_folder_since_the_walk_is_unknown(self) -> None:
        link = os.path.join(self.directory, "cache-link")
        os.symlink(self.scene.operator_cache, link)
        self.scene.autopkg_preferences["CACHE_DIR"] = link
        elsewhere = os.path.join(self.directory, "elsewhere")
        os.makedirs(elsewhere)
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            self.assertNotEqual(self.cache_rows(scene), ["autopkg-cache.not-measured"])
            os.unlink(link)
            os.symlink(elsewhere, link)
            rows = self.cache_rows(scene)
        self.assertEqual(rows, ["autopkg-cache.not-measured"])

    def test_a_survey_with_unreadable_records_is_unknown(self) -> None:
        with self.scene.isolated() as scene:
            scene.publish_light_view()
            path = os.path.join(scene.support, operator_cache.SURVEY_NAME)
            with open(path) as handle:
                document = json.load(handle)
            document["survey"]["folders"] = [{"identifier": 1}]
            document["survey"]["duplicates"] = [{"folders": [None]}]
            with open(path, "w") as handle:
                json.dump(document, handle)
            self.assertEqual(self.cache_rows(scene), ["autopkg-cache.not-measured"])

    def test_duplicates_are_grouped_by_the_overrides_named_now(self) -> None:
        first: operator_cache.Folder = {
            "identifier": "com.a.download.Thing",
            "path": "/c/com.a.download.Thing",
            "bytes": 1,
            "held": [],
        }
        second: operator_cache.Folder = {
            "identifier": "com.b.download.Thing",
            "path": "/c/com.b.download.Thing",
            "bytes": 1,
            "held": [],
        }
        found = operator_cache.survey("", MB, set())
        found["root"] = "/c"
        found["folders"] = [first, second]
        found["duplicates"] = operator_cache.duplicates(found["folders"], {})
        found["surveyed_utc"] = "2026-12-25T00:00:00Z"
        pin: override_download.Pin = {
            "override_path": "",
            "override_identifier": "com.b.download.Thing",
            "download": "",
            "unknown": "",
            "chain": ["com.b.download.Thing"],
        }
        with (
            unittest.mock.patch.object(
                operator_cache, "published_with_start", lambda _: (found, "", None)
            ),
            unittest.mock.patch.object(operator_cache.dtcommon, "age_seconds", lambda _: 0.0),
        ):
            reported = operator_cache.reported(
                "/s/status.json", MB, lambda _: set(), lambda: "/c", lambda: {"b": pin}
            )
        self.assertEqual(
            [entry["in_use"] for entry in reported["duplicates"]], ["com.b.download.Thing"]
        )


if __name__ == "__main__":
    unittest.main()
