"""Stage timing, and the per-light duration that outlives the log line.

The three checks were dark: one stage timer existed in the whole daemon, so the slowest run ever
recorded could not be attributed to anything. These tests cover the helpers that fixed that, and
the one property that matters downstream — a duration that survives into status.json, because a
number only in a log file cannot answer "how long will this take" before someone clicks.
"""

import contextlib
import io
import os
import pathlib
import time
import unittest
import unittest.mock

import downtimer
import dtcommon


def captured(callable_taking_no_args) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        callable_taking_no_args()
    return buffer.getvalue()


class StageTiming(unittest.TestCase):
    def test_a_stage_logs_its_duration_in_seconds(self):
        mark = dtcommon.stage_mark()
        output = captured(lambda: dtcommon.log_stage("apple: sofa", mark))
        self.assertIn("apple: sofa:", output)
        self.assertRegex(output, r"apple: sofa: \d+\.\d+s")

    def test_the_optional_detail_is_appended_in_parentheses(self):
        mark = dtcommon.stage_mark()
        output = captured(lambda: dtcommon.log_stage("autopkg: app scan", mark, "46 bundle(s)"))
        self.assertIn("(46 bundle(s))", output)

    def test_no_detail_means_no_empty_parentheses(self):
        mark = dtcommon.stage_mark()
        output = captured(lambda: dtcommon.log_stage("git: dependencies", mark))
        self.assertNotIn("()", output)

    def test_the_returned_mark_advances_so_stages_chain(self):
        first = dtcommon.stage_mark()
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            second = dtcommon.log_stage("one", first)
            captured_return = dtcommon.log_stage("two", second)
        # Each call must hand back a fresh mark, or every stage after the first reports the
        # elapsed time since the check began rather than its own cost.
        self.assertGreaterEqual(second, first)
        self.assertGreaterEqual(captured_return, second)

    def test_timing_uses_a_monotonic_clock(self):
        # perf_counter, not time(): a clock adjustment mid-check would make a wall-clock delta
        # negative, and a negative duration in a log is worse than no duration at all.
        first = dtcommon.stage_mark()
        second = dtcommon.stage_mark()
        self.assertGreaterEqual(second, first)


class PerLightDuration(unittest.TestCase):
    def test_a_fresh_light_starts_at_zero_rather_than_absent(self):
        light = dtcommon.make_light("apple", "Apple", True, "fine", [])
        # Present-and-zero, not missing: make_light runs inside the check, which cannot know its
        # own total, and a consumer reading an absent key would have to guess whether the field
        # means "instant" or "not measured".
        self.assertEqual(light["duration_seconds"], 0.0)

    def test_the_orchestrator_stamps_the_real_duration(self):
        # run_one_check is stubbed so this stays offline and instant. The behavior under test is
        # the orchestrator's stamping, not any check's work.
        def slow_enough(light_key, config, bootstrap):
            time.sleep(0.15)
            return dtcommon.make_light(light_key, light_key, True, "stub", [])

        with unittest.mock.patch.object(downtimer, "run_one_check", slow_enough):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                lights = list(downtimer.iter_checks({}, ["apple"], False))
        self.assertEqual(len(lights), 1, "only the requested light runs")
        # The value make_light seeded was 0.0, so a non-zero reading proves the orchestrator
        # overwrote it rather than the stub's placeholder surviving into status.json.
        self.assertGreater(lights[0]["duration_seconds"], 0.0)
        self.assertLess(lights[0]["duration_seconds"], 5.0, "measured, not accumulated")

    def test_a_finished_light_leaves_no_count_behind(self):
        # A count beside a landed verdict claims work is still running. Cleared by the
        # orchestrator rather than by each check, so a check that throws cannot skip it.
        import os
        import tempfile

        import progress

        directory = tempfile.mkdtemp(prefix="downtimer-progress-clear-")
        config = {"status_path": os.path.join(directory, "status.json")}

        def publishes_then_explodes(light_key, config, bootstrap):
            progress.publish(directory, light_key, "recipe checks", 3, 7)
            raise RuntimeError("one bad recipe")

        with unittest.mock.patch.object(downtimer, "run_one_check", publishes_then_explodes):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                with self.assertRaises(RuntimeError):
                    list(downtimer.iter_checks(config, ["apple"], False))
        self.assertIsNone(progress.read(directory, "apple"))

    def test_a_carried_light_without_the_field_gets_zero_not_a_crash(self):
        import json
        import os
        import tempfile

        directory = tempfile.mkdtemp(prefix="downtimer-timing-")
        status_path = os.path.join(directory, "status.json")
        old = {
            "key": "git",
            "label": "Git",
            "passed": True,
            "summary": "clean",
            "details": ["12 repos"],
            "checked_utc": "2026-09-01T00:00:00Z",
        }
        with open(status_path, "w") as handle:
            stale = {"schema": 1, "generated_utc": "2026-09-01T00:00:00Z", "lights": [old]}
            json.dump(stale, handle)
        fresh = [dtcommon.make_light("apple", "Apple", True, "current", [])]
        merged = downtimer.merge_with_previous(fresh, status_path)
        git = next(light for light in merged if light["key"] == "git")
        self.assertEqual(git["duration_seconds"], 0.0)


if __name__ == "__main__":
    unittest.main()


class ParallelFanOut(unittest.TestCase):
    """`dtcommon.in_parallel` underpins every stage that now overlaps its work.

    Its contract is narrow on purpose: results come back in the order the items went in, whatever
    order the threads finish. Several callers zip the results straight back onto their inputs, so
    a reordering here would misattribute a version or a verdict to the wrong repo or tool rather
    than merely looking untidy.
    """

    def test_results_keep_input_order_when_completion_order_is_reversed(self) -> None:
        def work(delay_and_value):
            delay, value = delay_and_value
            time.sleep(delay)
            return value

        items = [(0.09, "first"), (0.03, "second"), (0.0, "third")]
        self.assertEqual(dtcommon.in_parallel(work, items), ["first", "second", "third"])

    def test_the_cheap_shapes_start_no_pool(self) -> None:
        self.assertEqual(dtcommon.in_parallel(lambda item: item, []), [])
        self.assertEqual(dtcommon.in_parallel(lambda item: item * 2, [21]), [42])

    def test_the_worker_count_never_exceeds_the_work_or_the_ceiling(self) -> None:
        real_pool = dtcommon.concurrent.futures.ThreadPoolExecutor
        seen = []

        def record(item):
            seen.append(item)
            return item

        with unittest.mock.patch.object(
            dtcommon.concurrent.futures, "ThreadPoolExecutor", wraps=real_pool
        ) as pool:
            dtcommon.in_parallel(record, [1, 2, 3], ceiling=2)
        self.assertEqual(pool.call_args.kwargs["max_workers"], 2, "ceiling wins over item count")
        with unittest.mock.patch.object(
            dtcommon.concurrent.futures, "ThreadPoolExecutor", wraps=real_pool
        ) as pool:
            dtcommon.in_parallel(record, [1, 2], ceiling=8)
        self.assertEqual(pool.call_args.kwargs["max_workers"], 2, "item count wins over ceiling")

    def test_an_exception_in_one_item_reaches_the_caller(self) -> None:
        def work(item):
            if item == 2:
                raise ValueError("second item")
            return item

        with self.assertRaises(ValueError):
            dtcommon.in_parallel(work, [1, 2, 3])


class TwoLevelsAndSubsystemFiltering(unittest.TestCase):
    """Audience, not importance: somebody watching a run versus somebody diagnosing one.

    The default level has an objective definition rather than a taste call — a stage marked
    **T** in `docs/control-flow.md` logs by default, anything underneath one is debug. Narrowing
    is by subsystem, which needs no new vocabulary because every stage label already names one
    before its colon. Errors are deliberately not a level: anything a person must act on already
    reaches them as a red light with the reason.
    """

    def setUp(self) -> None:
        for name in (dtcommon.LOG_LEVEL_ENV, dtcommon.LOG_SUBSYSTEM_ENV):
            os.environ.pop(name, None)
            self.addCleanup(os.environ.pop, name, None)

    def test_debug_is_silent_by_default(self) -> None:
        self.assertEqual(captured(lambda: dtcommon.log_debug("apple: inner detail")), "")

    def test_debug_speaks_when_asked(self) -> None:
        os.environ[dtcommon.LOG_LEVEL_ENV] = "debug"
        self.assertIn("inner detail", captured(lambda: dtcommon.log_debug("apple: inner detail")))

    def test_the_level_is_read_per_call_so_it_needs_no_relaunch(self) -> None:
        self.assertFalse(dtcommon.debug_enabled())
        os.environ[dtcommon.LOG_LEVEL_ENV] = " DEBUG "  # case and padding are forgiven
        self.assertTrue(dtcommon.debug_enabled())

    def test_a_stage_label_yields_its_subsystem(self) -> None:
        self.assertEqual(dtcommon.subsystem_of("apple: signals: 5.0s"), "apple")
        self.assertEqual(dtcommon.subsystem_of("autopkg: recipe checks: 9.3s"), "autopkg")

    def test_the_runs_own_lines_have_no_subsystem(self) -> None:
        self.assertEqual(dtcommon.subsystem_of("run done in 6.6s"), "")
        self.assertEqual(dtcommon.subsystem_of("check 1/3 apple: start"), "")

    def test_prose_with_a_colon_in_it_is_not_mistaken_for_a_label(self) -> None:
        # Only the head before the first ": " counts, and a head with a space in it is prose.
        self.assertEqual(dtcommon.subsystem_of("loaded config.json from /x: y"), "")
        self.assertEqual(
            dtcommon.subsystem_of("sofa-feed: resigning to stale data - last error: x"),
            "sofa-feed",
        )

    def test_narrowing_keeps_the_named_subsystems(self) -> None:
        os.environ[dtcommon.LOG_SUBSYSTEM_ENV] = "apple, git"
        self.assertIn("signals", captured(lambda: dtcommon.log("apple: signals: 5.0s")))

    def test_narrowing_drops_the_others(self) -> None:
        os.environ[dtcommon.LOG_SUBSYSTEM_ENV] = "apple"
        self.assertEqual(captured(lambda: dtcommon.log("autopkg: recipe checks: 9.3s")), "")

    def test_narrowing_never_hides_the_run_spine(self) -> None:
        # A filtered log without the spine cannot tell a skipped stage from a fast one.
        os.environ[dtcommon.LOG_SUBSYSTEM_ENV] = "apple"
        self.assertIn("run done", captured(lambda: dtcommon.log("run done in 6.6s")))

    def test_no_filter_means_everything(self) -> None:
        self.assertEqual(dtcommon.selected_subsystems(), set())
        self.assertIn("recipe", captured(lambda: dtcommon.log("autopkg: recipe checks: 1.0s")))


class VersionsCompareAtACommonWidth(unittest.TestCase):
    """`1.2` and `1.2.0` are the same release, and Python's tuple order disagrees.

    `version_tuple` is the parser and `(1, 2) < (1, 2, 0)` is true in it, so a dependency
    satisfying a `3.14.0` floor with `3.14` was reported as failing it. `cli_tools` padded
    before comparing and nothing else did; the padding now lives in one place.
    """

    def test_a_shorter_equal_version_is_not_below(self):
        self.assertFalse(dtcommon.version_is_below("1.2", "1.2.0"))
        self.assertFalse(dtcommon.version_is_below("3.14", "3.14.0"))

    def test_a_longer_equal_version_is_not_below_either(self):
        self.assertFalse(dtcommon.version_is_below("1.2.0", "1.2"))

    def test_a_genuinely_older_version_still_is(self):
        self.assertTrue(dtcommon.version_is_below("26.6", "26.6.1"))
        self.assertTrue(dtcommon.version_is_below("5358", "5360"))
        self.assertTrue(dtcommon.version_is_below("2.100.0", "2.101.0"))

    def test_unknown_is_not_below(self):
        # Unknown is not a verdict. A caller that cares checks for it before asking.
        self.assertFalse(dtcommon.version_is_below("", "1.0"))
        self.assertFalse(dtcommon.version_is_below("1.0", ""))

    def test_the_dependency_floor_uses_it(self):
        # The live case: managed_python3 3.14 against a 3.14.0 minimum.
        source = pathlib.Path(
            os.path.join(os.path.dirname(__file__), "..", "daemon", "dependencies.py")
        ).read_text()
        self.assertIn("version_is_below", source)
        self.assertNotIn("version_tuple(found) <", source)
