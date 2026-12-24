"""autopkg's own cache over its threshold: what is measured, what is handed over, what is unknown.

Fixtures only: a cache folder per test, sized by the bytes written into it. Nothing reads the
host's cache: the survey is handed its root, and the report is built inside a scene.
"""

import os
import re
import shlex
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Sequence

import operator_cache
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
            self.assertIn(operator_cache.CATEGORY, report["checked"])
            scene.config["autopkg"]["operator_cache_threshold_gb"] = 0
            report = resolutions.build_report(scene.config, scene.status_path)
            self.assertNotIn(operator_cache.CATEGORY, report["checked"])


if __name__ == "__main__":
    unittest.main()
