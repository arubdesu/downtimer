"""Churn recording, which is what decision 66's convergence windows should be set from.

The property that matters is that a line is appended only when the *actionable* answer changed.
A fingerprint that moves on incidental text would inflate every rate the module exists to
measure, and one that never moves would report no churn on a light that changes daily.
"""

import json
import os
import tempfile
import threading
import unittest

import churn


def light(key: str, passed: bool = False) -> dict:
    return {"key": key, "label": key, "passed": passed, "summary": "s", "details": ["d"]}


class Fingerprinting(unittest.TestCase):
    def test_the_same_answer_fingerprints_the_same(self):
        first = churn.fingerprint(light("git"), ["a", "b"])
        second = churn.fingerprint(light("git"), ["b", "a"])
        self.assertEqual(first, second, "title order must not matter")

    def test_a_new_finding_changes_it(self):
        self.assertNotEqual(
            churn.fingerprint(light("git"), ["a"]), churn.fingerprint(light("git"), ["a", "b"])
        )

    def test_flipping_pass_changes_it_even_with_the_same_findings(self):
        self.assertNotEqual(
            churn.fingerprint(light("git", passed=False), ["a"]),
            churn.fingerprint(light("git", passed=True), ["a"]),
        )

    def test_details_do_not_change_it(self):
        noisy = light("git")
        noisy["details"] = ["a wholly different detail line"]
        # Details include incidental text. If they counted, every run would look like churn and
        # the measured rate would be the run cadence rather than the churn rate.
        self.assertEqual(churn.fingerprint(light("git"), ["a"]), churn.fingerprint(noisy, ["a"]))


class Recording(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-churn-")
        self.path = os.path.join(self.directory, churn.CHURN_FILENAME)

    def write_resolutions(self, titles_by_light: dict) -> None:
        resolutions = [
            {"light": key, "title": title}
            for key, titles in titles_by_light.items()
            for title in titles
        ]
        with open(os.path.join(self.directory, "resolutions.json"), "w") as handle:
            json.dump({"resolutions": resolutions}, handle)

    def lines(self) -> list:
        return churn.read_lines(self.path)

    def test_the_first_run_records_each_light_once(self):
        self.write_resolutions({"git": ["a"]})
        churn.record(self.directory, [light("git"), light("apple")], "2026-09-01T00:00:00Z")
        self.assertEqual(len(self.lines()), 2)
        self.assertTrue(all(item["first"] for item in self.lines()), "both marked as first")

    def test_an_unchanged_light_appends_nothing(self):
        self.write_resolutions({"git": ["a"]})
        churn.record(self.directory, [light("git")], "2026-09-01T00:00:00Z")
        churn.record(self.directory, [light("git")], "2026-09-01T01:00:00Z")
        # The whole point: a run that finds the same thing is not churn, or the rate measured
        # would be the schedule.
        self.assertEqual(len(self.lines()), 1)

    def test_a_changed_light_appends_one_line(self):
        self.write_resolutions({"git": ["a"]})
        churn.record(self.directory, [light("git")], "2026-09-01T00:00:00Z")
        self.write_resolutions({"git": ["a", "b"]})
        churn.record(self.directory, [light("git")], "2026-09-02T00:00:00Z")
        self.assertEqual(len(self.lines()), 2)
        self.assertFalse(self.lines()[-1]["first"])

    def test_missing_resolutions_are_not_fatal(self):
        # resolutions.json is published best-effort after the status write, so it can be absent.
        self.assertIsNone(churn.record(self.directory, [light("git")], "2026-09-01T00:00:00Z"))
        self.assertEqual(len(self.lines()), 1)

    def test_a_corrupt_line_does_not_stop_the_read(self):
        with open(self.path, "w") as handle:
            handle.write('{"light": "git", "fingerprint": "aaa", "utc": "2026-09-01T00:00:00Z"}\n')
            handle.write("{not json\n")
        self.assertEqual(len(self.lines()), 1)
        self.assertEqual(churn.last_fingerprints(churn.read_lines(self.path)), {"git": "aaa"})


class Summarizing(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-churn-")

    def seed(self, stamps: list) -> None:
        with open(os.path.join(self.directory, churn.CHURN_FILENAME), "w") as handle:
            for index, stamp in enumerate(stamps):
                handle.write(
                    json.dumps(
                        {
                            "light": "git",
                            "utc": stamp,
                            "fingerprint": str(index),
                            "first": index == 0,
                        }
                    )
                    + "\n"
                )

    def test_the_first_record_is_not_counted_as_a_change(self):
        self.seed(["2026-09-01T00:00:00Z"])
        summary = churn.summarize(self.directory)[0]
        # A light appearing is not a change. Counting it would report churn on a machine that
        # has run exactly once.
        self.assertEqual(summary["changes"], 0)
        self.assertIsNone(summary["mean_days_between_changes"])

    def test_the_mean_interval_spans_changes_not_observations(self):
        self.seed(["2026-09-01T00:00:00Z", "2026-09-03T00:00:00Z", "2026-09-05T00:00:00Z"])
        summary = churn.summarize(self.directory)[0]
        self.assertEqual(summary["changes"], 2)
        self.assertEqual(summary["window_days"], 4.0)
        self.assertEqual(summary["mean_days_between_changes"], 2.0)

    def test_confidence_needs_enough_changes(self):
        self.seed(["2026-09-0{}T00:00:00Z".format(day) for day in range(1, 4)])
        self.assertFalse(churn.summarize(self.directory)[0]["confident"])
        self.seed(["2026-09-0{}T00:00:00Z".format(day) for day in range(1, 8)])
        self.assertTrue(churn.summarize(self.directory)[0]["confident"])


if __name__ == "__main__":
    unittest.main()


class ConcurrentRecording(unittest.TestCase):
    """Three checks can record at once: the launchd agents coincide, and a menubar full re-scan
    launches all three deliberately. The append is a read-modify-write, so it is locked."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-churn-concurrent-")
        self.path = os.path.join(self.directory, churn.CHURN_FILENAME)

    def test_simultaneous_recorders_do_not_both_append_the_same_first_observation(self) -> None:
        lights = [light("git")]
        # The barrier counts only the recorders; the main thread joins rather than waiting on it.
        recorder_count = 4
        barrier = threading.Barrier(recorder_count)

        def record_once() -> None:
            barrier.wait()
            churn.record(self.directory, lights, "2026-09-01T00:00:00Z")

        threads = [threading.Thread(target=record_once) for _ in range(recorder_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "a recorder never returned; the lock deadlocked")
        entries = churn.read_lines(self.path)
        self.assertEqual(
            len(entries), 1, "four racing recorders, one observation: {}".format(entries)
        )
        self.assertEqual(entries[0]["light"], "git")

    def test_changed_lines_is_pure_and_reports_only_moved_fingerprints(self) -> None:
        lights = [light("git"), light("apple")]
        titles: dict = {}
        first = churn.changed_lines(lights, titles, {}, "2026-09-01T00:00:00Z")
        self.assertEqual(len(first), 2, "nothing recorded yet, so both are new")
        settled = {
            str(json.loads(line)["light"]): str(json.loads(line)["fingerprint"]) for line in first
        }
        again = churn.changed_lines(lights, titles, settled, "2026-09-01T01:00:00Z")
        self.assertEqual(again, [], "unchanged answers append nothing")
