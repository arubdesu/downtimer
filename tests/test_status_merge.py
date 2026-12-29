"""Keeping verdicts across a partial run.

`--only` existed for the three launchd agents, which overlap a few times a day. The menu's
per-light re-scan makes partial runs a per-minute event, and everything that was merely untidy
at three times a day is a visible defect at that rate: a note appended once per pass, a light
whose age is really the run's age. These tests pin the merge that prevents both.
"""

import contextlib
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple

import artifacts
import downtimer
import dtcommon
import resolutions


def write_status(path: str, generated: str, lights: list) -> None:
    with open(path, "w") as handle:
        json.dump({"schema": 1, "generated_utc": generated, "lights": lights}, handle)


class LightStamping(unittest.TestCase):
    def test_every_light_carries_its_own_check_time(self):
        light = dtcommon.make_light("apple", "Apple", True, "fine", [])
        self.assertIn("checked_utc", light)
        # Same format as generated_utc, so the app parses both with one ISO8601DateFormatter.
        self.assertRegex(light["checked_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_a_failed_light_is_stamped_too(self):
        # The fail-closed helper bypasses every check body, so it is the easiest place for a
        # missing stamp to slip through — and a red light with no date is the one you most want
        # to know the age of.
        light = dtcommon.failed_light("git", "Git", "osquery absent")
        self.assertRegex(light["checked_utc"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


class MergingWithPrevious(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-merge-")
        self.status_path = os.path.join(self.directory, "status.json")

    def previous(self, **overrides) -> dict:
        light = {
            "key": "git",
            "label": "Git",
            "passed": True,
            "summary": "all clean",
            "details": ["12 repos"],
            "checked_utc": "2026-09-01T00:00:00Z",
        }
        light.update(overrides)
        return light

    def test_a_skipped_light_keeps_the_date_of_the_check_that_produced_it(self):
        write_status(self.status_path, "2026-09-01T00:00:00Z", [self.previous()])
        fresh = [dtcommon.make_light("apple", "Apple", True, "current", [])]
        merged = downtimer.merge_with_previous(fresh, self.status_path)
        git = next(light for light in merged if light["key"] == "git")
        # Not the current run's stamp: this is the whole reason the field is per-light. If the
        # merge re-stamped it, an hours-old kept verdict would read as freshly checked.
        self.assertEqual(git["checked_utc"], "2026-09-01T00:00:00Z")

    def test_the_carried_note_is_added_once_however_many_passes_carry_it(self):
        write_status(self.status_path, "2026-09-01T00:00:00Z", [self.previous()])
        fresh = [dtcommon.make_light("apple", "Apple", True, "current", [])]
        # Three Apple-only re-scans in a row, each reading back the file the last one wrote.
        for _ in range(3):
            merged = downtimer.merge_with_previous(fresh, self.status_path)
            write_status(self.status_path, "2026-09-02T00:00:00Z", merged)
        git = next(light for light in merged if light["key"] == "git")
        occurrences = git["details"].count(downtimer.CARRIED_NOTE)
        self.assertEqual(occurrences, 1, "note accumulated: {}".format(git["details"]))
        self.assertEqual(git["details"][0], "12 repos", "the real detail survived")

    def test_a_light_from_before_the_field_existed_dates_from_its_run(self):
        stale = self.previous()
        del stale["checked_utc"]
        write_status(self.status_path, "2026-08-30T12:00:00Z", [stale])
        fresh = [dtcommon.make_light("apple", "Apple", True, "current", [])]
        merged = downtimer.merge_with_previous(fresh, self.status_path)
        git = next(light for light in merged if light["key"] == "git")
        # Falling back to the file's own stamp keeps a kept light older than the fresh one,
        # which is the property that matters. Defaulting to "now" would invert it.
        self.assertEqual(git["checked_utc"], "2026-08-30T12:00:00Z")

    def test_a_light_never_run_fails_rather_than_vanishing(self):
        fresh = [dtcommon.make_light("apple", "Apple", True, "current", [])]
        merged = downtimer.merge_with_previous(fresh, self.status_path)
        self.assertEqual(tuple(light["key"] for light in merged), downtimer.LIGHT_ORDER)
        for key in ("git", "thirdparty"):
            light = next(item for item in merged if item["key"] == key)
            self.assertFalse(light["passed"], "{} must not pass on no evidence".format(key))

    def test_the_order_is_always_light_order_whatever_order_checks_finished_in(self):
        fresh = [
            dtcommon.make_light("thirdparty", "Third-party", True, "ok", []),
            dtcommon.make_light("apple", "Apple", True, "ok", []),
            dtcommon.make_light("git", "Git", True, "ok", []),
        ]
        merged = downtimer.merge_with_previous(fresh, self.status_path)
        # The icon fills circles by position, so a reordered array would paint one check's
        # verdict onto another check's circle.
        self.assertEqual(tuple(light["key"] for light in merged), downtimer.LIGHT_ORDER)


class ReadingPreviousStatus(unittest.TestCase):
    def test_a_missing_file_carries_nothing_and_offers_no_date(self):
        lights, stamp = downtimer.read_previous_lights("/nonexistent/status.json")
        self.assertEqual(lights, {})
        self.assertEqual(stamp, "", "an invented date would be worse than none")

    def test_a_corrupt_file_is_not_a_crash(self):
        directory = tempfile.mkdtemp(prefix="downtimer-merge-")
        path = os.path.join(directory, "status.json")
        with open(path, "w") as handle:
            handle.write("{not json")
        lights, stamp = downtimer.read_previous_lights(path)
        self.assertEqual((lights, stamp), ({}, ""))

    def test_a_file_nested_past_the_decoders_depth_is_not_a_crash(self):
        # json raises RecursionError, no ValueError, and the pass wrote no status at all.
        directory = tempfile.mkdtemp(prefix="downtimer-merge-")
        self.addCleanup(shutil.rmtree, directory, True)
        path = os.path.join(directory, "status.json")
        with open(path, "w") as handle:
            handle.write("[" * 200000 + "]" * 200000)
        self.assertEqual(downtimer.read_previous_lights(path), ({}, ""))

    def test_a_non_string_stamp_is_dropped_rather_than_carried(self):
        directory = tempfile.mkdtemp(prefix="downtimer-merge-")
        path = os.path.join(directory, "status.json")
        with open(path, "w") as handle:
            json.dump({"generated_utc": 20260902, "lights": []}, handle)
        _, stamp = downtimer.read_previous_lights(path)
        self.assertEqual(stamp, "", "an int would reach the app as an unparseable date")


if __name__ == "__main__":
    unittest.main()


class OnePublishIsOneCriticalSection(unittest.TestCase):
    """The status write and the artifacts derived from it have to agree with each other.

    They were two lock acquisitions with a gap between them, which the re-check can land in:
    it takes the same lock, closes the reasons a light was failing for, publishes both files,
    and then the run that was mid-publish rebuilds `resolutions.json` wholesale and puts those
    rows back. Nothing is torn and nothing is lost - the two documents simply describe
    different machines until something later happens to agree with itself.
    """

    def test_the_status_write_and_the_derived_artifacts_share_one_lock(self):
        acquisitions = []
        events = []
        real_lock = artifacts.state_lock

        @contextlib.contextmanager
        def counting_lock(status_path):
            acquisitions.append(status_path)
            events.append("lock")
            with real_lock(status_path) as error:
                yield error
            events.append("unlock")

        with tempfile.TemporaryDirectory() as directory:
            status_path = os.path.join(directory, "status.json")
            with (
                unittest.mock.patch.object(artifacts, "state_lock", counting_lock),
                unittest.mock.patch.object(
                    downtimer.dependencies,
                    "measure_all",
                    side_effect=lambda config, support_dir="", status_path="": (
                        events.append("measure") or {}
                    ),
                ),
                unittest.mock.patch.object(
                    downtimer,
                    "publish_dependency_manifest",
                    side_effect=lambda *a, **k: events.append("manifest"),
                ),
                unittest.mock.patch.object(
                    resolutions,
                    "publish",
                    side_effect=lambda *a, **k: events.append("resolutions") or None,
                ),
            ):
                downtimer.publish_pass(
                    status_path,
                    {},
                    [dtcommon.make_light("apple", "Apple", True, "done", [])],
                    dtcommon.utc_now(),
                )
        self.assertEqual(len(acquisitions), 1, "two acquisitions leave a window between them")
        self.assertEqual(events[:2], ["measure", "lock"], "measured once, before the lock")
        self.assertEqual(events[-1], "unlock")
        self.assertIn("resolutions", events[1:-1], "the report is rebuilt inside the section")
        self.assertIn("manifest", events[1:-1])

    def test_dependencies_are_measured_once_before_the_lock_and_handed_to_both(self):
        events = []
        real_lock = artifacts.state_lock

        @contextlib.contextmanager
        def recording_lock(status_path):
            events.append("lock")
            with real_lock(status_path) as error:
                yield error

        def measure(name, config, path=""):
            events.append("measure " + name)
            return True, name + ": fixture", "9.9.9"

        handed = []
        with tempfile.TemporaryDirectory() as directory:
            status_path = os.path.join(directory, "status.json")
            with (
                unittest.mock.patch.object(artifacts, "state_lock", recording_lock),
                unittest.mock.patch.object(downtimer.dependencies, "measure_dependency", measure),
                unittest.mock.patch.object(
                    resolutions,
                    "publish",
                    side_effect=lambda path, config, verdicts=None: handed.append(verdicts),
                ),
            ):
                downtimer.publish_pass(
                    status_path,
                    {"git": {"enabled": True}},
                    [dtcommon.make_light("apple", "Apple", True, "done", [])],
                    dtcommon.utc_now(),
                )
            with open(os.path.join(directory, "dependencies.json")) as handle:
                manifest = json.load(handle)
        names = [entry["name"] for entry in downtimer.dependencies.DEPENDENCIES]
        # Every measurement before any lock: the first is the verdict cache's short merge, the
        # second the publish's critical section.
        self.assertEqual(events, ["measure " + name for name in names] + ["lock", "lock"])
        self.assertEqual(sorted(handed[0]), sorted(names), "the report got the same verdicts")
        self.assertEqual({tool["found_version"] for tool in manifest["tools"]}, {"9.9.9"})


class AReportThatWasNotWrittenIsSaid(unittest.TestCase):
    """A resolver that raises, or a report write that fails, leaves the previous report on disk.
    The raise ended the run and left the later lights unpublished; the failed write was a log line
    only. Either way status.json now says the findings are an earlier pass's."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="dt-report-not-refreshed-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.status_path = os.path.join(self.directory, "status.json")
        artifacts.publish(
            os.path.join(self.directory, resolutions.RESOLUTIONS_FILENAME),
            resolutions.RESOLUTIONS_SCHEMA,
            {"generated_utc": "2026-12-01T00:00:00Z", "resolutions": []},
        )

    def publish(self, report: Any, light_key: str = "apple") -> Tuple[Any, Dict[str, Any]]:
        with (
            unittest.mock.patch.object(
                downtimer.dependencies,
                "measure_all",
                lambda config, support_dir="", status_path="": {},
            ),
            unittest.mock.patch.object(downtimer, "publish_dependency_manifest"),
            unittest.mock.patch.object(resolutions, "publish", report),
        ):
            outcome = downtimer.publish_pass(
                self.status_path,
                {},
                [dtcommon.make_light(light_key, light_key, True, "done", [])],
                dtcommon.utc_now(),
            )
        status, error = artifacts.load(self.status_path, resolutions.STATUS_SCHEMA)
        self.assertFalse(error, error)
        return outcome, status

    def test_a_failed_snooze_write_after_the_report_landed_is_no_report_error(self) -> None:
        # The report is on disk; only status.json's snooze marks did not write. Answered as the
        # report's error, the pass marked the new report not refreshed.
        artifacts.publish(self.status_path, resolutions.STATUS_SCHEMA, {"lights": []})
        real_publish = artifacts.publish

        def refuse_status(path: str, schema: int, payload: Any) -> str:
            if path == self.status_path:
                return "disk full"
            return real_publish(path, schema, payload)

        def snooze(status_path: str, status: Dict[str, Any], report: Dict[str, Any]) -> None:
            status["snoozed"] = True

        report = {"generated_utc": "2026-12-25T00:00:00Z", "resolutions": []}
        with (
            unittest.mock.patch.object(resolutions, "build_report", lambda *_: dict(report)),
            unittest.mock.patch.object(resolutions.snoozes, "apply_documents", snooze),
            unittest.mock.patch.object(resolutions.artifacts, "publish", refuse_status),
        ):
            self.assertIsNone(resolutions.publish(self.status_path, {}))
        written, error = artifacts.load(
            os.path.join(self.directory, resolutions.RESOLUTIONS_FILENAME),
            resolutions.RESOLUTIONS_SCHEMA,
        )
        self.assertEqual((error, written["generated_utc"]), ("", "2026-12-25T00:00:00Z"))

    def test_a_resolver_that_raises_does_not_end_the_pass(self) -> None:
        def raises(*_: Any, **__: Any) -> Any:
            raise KeyError("version")

        (_, stop), status = self.publish(raises)
        self.assertIsNone(stop, "the pass carries on to its next light")
        marked = status[downtimer.REPORT_NOT_REFRESHED_KEY]
        self.assertIn("KeyError", marked["error"])
        self.assertEqual(marked["report_generated_utc"], "2026-12-01T00:00:00Z")

    def test_a_failed_report_write_is_marked(self) -> None:
        (_, stop), status = self.publish(lambda *_, **__: "disk full")
        self.assertIsNone(stop)
        self.assertEqual(status[downtimer.REPORT_NOT_REFRESHED_KEY]["error"], "disk full")
        self.assertNotIn("pending", status[downtimer.REPORT_NOT_REFRESHED_KEY])

    def test_a_written_report_clears_the_mark(self) -> None:
        self.publish(lambda *_, **__: "disk full")
        _, status = self.publish(lambda *_, **__: None)
        self.assertNotIn(downtimer.REPORT_NOT_REFRESHED_KEY, status)

    def test_the_mark_stays_on_disk_until_the_report_lands(self) -> None:
        self.publish(lambda *_, **__: "disk full")
        seen: List[bool] = []

        def lands(status_path: str, *_: Any, **__: Any) -> Any:
            # What a reader sees between the status write and the report: still marked, as a
            # run stopped here would leave it. Then a snooze mark written as `publish` does.
            status, _load_error = artifacts.load(status_path, resolutions.STATUS_SCHEMA)
            seen.append(downtimer.REPORT_NOT_REFRESHED_KEY in status)
            status["snoozed_fixture"] = True
            artifacts.publish(status_path, resolutions.STATUS_SCHEMA, status)
            return None

        _, status = self.publish(lands)
        self.assertEqual(seen, [True])
        self.assertNotIn(downtimer.REPORT_NOT_REFRESHED_KEY, status)
        self.assertTrue(status.get("snoozed_fixture"), "the clear keeps what the publish wrote")

    def test_a_run_stopped_before_its_first_report_leaves_the_mark(self) -> None:
        def stopped(*_: Any, **__: Any) -> Any:
            # A stop arriving between the status write and the report, after a healthy pass.
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.publish(stopped)
        status, error = artifacts.load(self.status_path, resolutions.STATUS_SCHEMA)
        self.assertFalse(error, error)
        marked = status[downtimer.REPORT_NOT_REFRESHED_KEY]
        self.assertEqual(marked["report_generated_utc"], "2026-12-01T00:00:00Z")
        self.assertTrue(marked["error"])
        # Pending: the app says nothing while the daemon holds the state lock, and says it once
        # the lock is free, which is a run that stopped here.
        self.assertIs(marked.get("pending"), True)


class PublishingPerLight(unittest.TestCase):
    """A full pass now writes status.json after every light instead of once at the end.

    That is what lets the menubar turn one circle green while the slowest check is still
    running. It also introduces the one way this can go wrong: publish the newest light alone and
    the merge will describe the lights this same pass already re-ran as kept from an earlier run.
    """

    def publish(self, directory: str, completed: list) -> dict:
        """Publish one pass with the two best-effort side artifacts stubbed out.

        Both read the real support directory and shell out to verify dependencies, which would
        make these tests slow and machine-dependent for behavior they are not about.
        """
        status_path = os.path.join(directory, "status.json")
        started = dtcommon.utc_now()
        with (
            unittest.mock.patch.object(downtimer, "publish_dependency_manifest"),
            unittest.mock.patch.object(downtimer.dependencies, "measure_all", return_value={}),
        ):
            with unittest.mock.patch.object(resolutions, "publish", return_value=None):
                # The Git light on, since these passes publish its verdict.
                lights, stop_code = downtimer.publish_pass(
                    status_path, {"git": {"enabled": True}}, completed, started
                )
        self.assertIsNone(stop_code, "publishing should not have asked the run to stop")
        del lights
        with open(status_path) as handle:
            published = json.load(handle)
        return {light["key"]: light for light in published["lights"]}

    def test_each_light_lands_as_it_finishes_and_the_rest_still_read_as_pending(self):
        apple = dtcommon.make_light("apple", "Apple", True, "done", [])
        git = dtcommon.make_light("git", "Git", True, "done", [])
        with tempfile.TemporaryDirectory() as directory:
            after_first = self.publish(directory, [apple])
            self.assertEqual(after_first["apple"]["summary"], "done")
            # Nothing to keep on the first pass, so the other two are explicit rather than absent.
            self.assertFalse(after_first["git"]["passed"])
            self.assertEqual(sorted(after_first), ["apple", "git", "thirdparty"])

            after_second = self.publish(directory, [apple, git])
            self.assertEqual(after_second["git"]["summary"], "done")

    def test_a_light_already_run_this_pass_is_never_marked_carried_forward(self):
        apple = dtcommon.make_light("apple", "Apple", True, "done", [])
        git = dtcommon.make_light("git", "Git", True, "done", [])
        with tempfile.TemporaryDirectory() as directory:
            self.publish(directory, [apple])
            # Accumulating is the whole point: passing [git] alone here would keep apple.
            after_second = self.publish(directory, [apple, git])
        self.assertNotIn(downtimer.CARRIED_NOTE, after_second["apple"]["details"])
        self.assertNotIn(downtimer.CARRIED_NOTE, after_second["git"]["details"])
        self.assertIn(downtimer.CARRIED_NOTE, after_second["thirdparty"]["details"])


class ReconcilingALightsVerdict(unittest.TestCase):
    """Closing a finding clears the reason it was failing for, and can turn the square green.

    `status.json` and `resolutions.json` are written by different things, so closing the last
    finding used to leave a light failing until a whole light ran again. Retiring the verdict —
    drawing the square unknown — was the honest answer while a light's reasons were one
    sentence. They have a key and a category now, so a re-check clears the named reason it can
    verify, and a light whose every reason is closed passes.

    What has not changed is the refusal that decision 92 is about: a reason no row can close —
    a feed that would not answer, a check that verified nothing — never clears here.
    """

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-reconcile-")
        self.status = os.path.join(self.directory, "status.json")

    def write(self, failures: list, passed: bool = False) -> None:
        write_status(
            self.status,
            "2026-09-18T03:00:00Z",
            [
                {
                    "key": "thirdparty",
                    "label": "Third-party apps",
                    "passed": passed,
                    "summary": "; ".join(f["text"] for f in failures) or "fine",
                    "details": [],
                    "failures": failures,
                },
                {
                    "key": "git",
                    "label": "Git repos",
                    "passed": False,
                    "summary": "1 of 84 repos need attention",
                    "details": [],
                    "failures": [
                        dtcommon.failure(
                            "repos_need_attention",
                            "1 of 84 repos need attention",
                            category="git-repos",
                            count=1,
                        )
                    ],
                },
            ],
        )

    def light(self, key: str) -> dict:
        with open(self.status) as handle:
            lights = json.load(handle)["lights"]
        return next(light for light in lights if light["key"] == key)

    def test_the_last_reason_closing_turns_the_light_green(self):
        self.write(
            [
                dtcommon.failure(
                    "updates_available",
                    "2 update(s) available",
                    category="autopkg-updates",
                    count=2,
                )
            ]
        )
        note = resolutions.reconcile_light_verdict("autopkg-updates", self.status, [])
        self.assertIn("passes", note)
        reconciled = self.light("thirdparty")
        self.assertTrue(reconciled["passed"])
        self.assertEqual(reconciled["failures"], [])

    def test_one_reason_of_two_leaves_the_light_failing_and_says_why(self):
        self.write(
            [
                dtcommon.failure(
                    "updates_available",
                    "2 update(s) available",
                    category="autopkg-updates",
                    count=2,
                ),
                dtcommon.failure("apps_unused", "3 app(s) unused", category="unused-apps", count=3),
            ]
        )
        remaining = [{"light": "thirdparty", "category": "unused-apps", "blocks_light": True}]
        resolutions.reconcile_light_verdict("autopkg-updates", self.status, remaining)
        still = self.light("thirdparty")
        self.assertFalse(still["passed"])
        self.assertEqual([f["reason"] for f in still["failures"]], ["apps_unused"])
        self.assertEqual(still["summary"], "3 app(s) unused")

    def test_an_old_reports_checked_closes_nothing_while_it_was_not_refreshed(self):
        # The report on disk is an earlier pass's, so its `checked` with no rows says nothing
        # about a failure this pass found: only the category re-checked now is evidence.
        self.write(
            [
                dtcommon.failure(
                    "updates_available",
                    "2 update(s) available",
                    category="autopkg-updates",
                    count=2,
                ),
                dtcommon.failure("apps_unused", "3 app(s) unused", category="unused-apps", count=3),
            ]
        )
        with open(self.status) as handle:
            status = json.load(handle)
        status["report_not_refreshed"] = {"error": "disk full", "report_generated_utc": ""}
        with open(self.status, "w") as handle:
            json.dump(status, handle)
        resolutions.reconcile_light_verdict(
            "autopkg-updates", self.status, [], examined=["unused-apps"]
        )
        still = self.light("thirdparty")
        self.assertFalse(still["passed"])
        self.assertEqual([f["reason"] for f in still["failures"]], ["apps_unused"])

    def test_one_item_re_checked_closes_nothing_while_the_report_was_not_refreshed(self):
        # The rest of the category's items are the stale report's rows, so an empty category
        # is not evidence that the reason is closed.
        self.write(
            [
                dtcommon.failure(
                    "updates_available",
                    "2 update(s) available",
                    category="autopkg-updates",
                    count=2,
                )
            ]
        )
        with open(self.status) as handle:
            status = json.load(handle)
        status["report_not_refreshed"] = {"error": "disk full", "report_generated_utc": ""}
        with open(self.status, "w") as handle:
            json.dump(status, handle)
        resolutions.reconcile_light_verdict(
            "autopkg-updates", self.status, [], only_path="/Applications/Thing.app"
        )
        self.assertFalse(self.light("thirdparty")["passed"])

    def test_a_rewritten_summary_keeps_the_lights_caveat(self):
        # What the light could not verify stays said, as a snooze keeps it.
        self.write(
            [
                dtcommon.failure(
                    "updates_available",
                    "2 update(s) available",
                    category="autopkg-updates",
                    count=2,
                ),
                dtcommon.failure("apps_unused", "3 app(s) unused", category="unused-apps", count=3),
            ]
        )
        caveat = "compared with a cached SOFA feed (verified 36h ago)"
        with open(self.status) as handle:
            status = json.load(handle)
        status["lights"][0]["caveat"] = caveat
        with open(self.status, "w") as handle:
            json.dump(status, handle)
        remaining = [{"light": "thirdparty", "category": "unused-apps", "blocks_light": True}]
        resolutions.reconcile_light_verdict("autopkg-updates", self.status, remaining)
        self.assertEqual(self.light("thirdparty")["summary"], "3 app(s) unused; " + caveat)
        resolutions.reconcile_light_verdict("unused-apps", self.status, [])
        self.assertTrue(self.light("thirdparty")["summary"].endswith("; " + caveat))

    def test_a_rewritten_summary_still_names_the_missing_tool(self):
        self.write(
            [
                dtcommon.failure(
                    "updates_available", "2 updates", category="autopkg-updates", count=2
                ),
                dtcommon.failure("apps_unused", "3 app(s) unused", category="unused-apps", count=3),
            ]
        )
        with open(self.status) as handle:
            status = json.load(handle)
        status["lights"][0]["coverage"] = [
            {"tool": "osqueryi", "tool_state": "missing", "blocks": False, "unseen_text": "x"}
        ]
        with open(self.status, "w") as handle:
            json.dump(status, handle)
        remaining = [{"light": "thirdparty", "category": "unused-apps", "blocks_light": True}]
        partly = "Partly checked: osquery missing. "
        resolutions.reconcile_light_verdict("autopkg-updates", self.status, remaining)
        self.assertEqual(self.light("thirdparty")["summary"], partly + "3 app(s) unused")
        resolutions.reconcile_light_verdict("unused-apps", self.status, [])
        self.assertTrue(self.light("thirdparty")["passed"])
        self.assertTrue(self.light("thirdparty")["summary"].startswith(partly))

    def test_a_reason_no_row_can_close_never_clears(self):
        # Decision 92's case, unchanged: nothing in the window closes a check that verified
        # nothing, so no amount of empty rows may turn this green.
        self.write([dtcommon.failure("nothing_verified", "nothing verified")])
        resolutions.reconcile_light_verdict("autopkg-updates", self.status, [])
        stuck = self.light("thirdparty")
        self.assertFalse(stuck["passed"])
        self.assertEqual([f["reason"] for f in stuck["failures"]], ["nothing_verified"])

    def test_a_reason_naming_two_categories_needs_both_clear(self):
        self.write(
            [
                dtcommon.failure(
                    "apps_not_ready",
                    "4 app(s) not ready",
                    category="autopkg-overrides,autopkg-repos",
                    count=4,
                )
            ]
        )
        half = [{"light": "thirdparty", "category": "autopkg-repos", "blocks_light": True}]
        resolutions.reconcile_light_verdict("autopkg-overrides", self.status, half)
        self.assertFalse(self.light("thirdparty")["passed"], "half an answer is not an answer")
        resolutions.reconcile_light_verdict("autopkg-overrides", self.status, [])
        self.assertTrue(self.light("thirdparty")["passed"])

    def test_only_the_light_that_owns_the_category_is_touched(self):
        self.write(
            [
                dtcommon.failure(
                    "updates_available",
                    "2 update(s) available",
                    category="autopkg-updates",
                    count=2,
                )
            ]
        )
        resolutions.reconcile_light_verdict("autopkg-updates", self.status, [])
        self.assertFalse(self.light("git")["passed"], "git was never asked about")

    def test_a_non_blocking_row_does_not_hold_a_reason_open(self):
        self.write(
            [
                dtcommon.failure(
                    "updates_available",
                    "2 update(s) available",
                    category="autopkg-updates",
                    count=2,
                )
            ]
        )
        optional = [{"light": "thirdparty", "category": "autopkg-updates", "blocks_light": False}]
        resolutions.reconcile_light_verdict("autopkg-updates", self.status, optional)
        self.assertTrue(self.light("thirdparty")["passed"])

    def test_a_light_already_passing_is_left_alone(self):
        self.write([], passed=True)
        verdict = resolutions.reconcile_light_verdict("autopkg-updates", self.status, [])
        self.assertEqual(verdict, "")

    def test_a_status_without_reasons_is_retired_rather_than_recomputed(self):
        # An older status.json, written before a light said why in anything but prose. Nothing
        # can be mapped to a row, so the verdict is retired and the square draws unknown —
        # exactly the behavior that shipped before reasons existed.
        write_status(
            self.status,
            "2026-09-18T03:00:00Z",
            [
                {
                    "key": "thirdparty",
                    "label": "Third-party apps",
                    "passed": False,
                    "summary": "2 update(s) available",
                    "details": [],
                }
            ],
        )
        note = resolutions.reconcile_light_verdict("autopkg-updates", self.status, [])
        self.assertIn("retired", note)
        retired = self.light("thirdparty")
        self.assertFalse(retired["passed"], "the measurement stands; only its currency changed")
        self.assertIn("re-scan", retired["verdict_superseded"]["note"])

    def test_a_missing_status_file_is_reported_not_raised(self):
        note = resolutions.reconcile_light_verdict(
            "autopkg-updates", os.path.join(self.directory, "gone.json"), []
        )
        self.assertIn("not updated", note)


class AnOlderScanNeverOverwritesANewerOne(unittest.TestCase):
    """The lock serializes writes and says nothing about their order.

    Two runs of one light overlap — a scheduled agent and a menu re-scan, or two re-scans — and
    the slower one finishes last. Without this the scan that *started* first could publish over
    a newer result, and the icon would go backwards while looking freshly written.
    """

    def light(self, checked: str, passed: bool) -> dtcommon.Light:
        return {
            "key": "git",
            "label": "Git",
            "passed": passed,
            "summary": "s",
            "details": [],
            "checked_utc": checked,
            "duration_seconds": 1.0,
            "failures": [],
            "coverage": [],
        }

    def test_the_newer_measurement_wins_whichever_finished_last(self):
        older = self.light("2026-09-18T01:00:00Z", passed=False)
        newer = self.light("2026-09-18T02:00:00Z", passed=True)
        kept = downtimer.newer_of(older, newer)
        self.assertEqual(kept["checked_utc"], "2026-09-18T02:00:00Z")
        self.assertTrue(kept["passed"], "the older scan may not undo the newer verdict")

    def test_a_genuinely_newer_scan_replaces_the_previous_one(self):
        previous = self.light("2026-09-18T01:00:00Z", passed=True)
        fresh = self.light("2026-09-18T02:00:00Z", passed=False)
        self.assertFalse(downtimer.newer_of(fresh, previous)["passed"])

    def test_the_same_instant_prefers_the_fresh_one(self):
        # Equal stamps mean nothing can be shown to be older; refusing the write would strand
        # the light on whichever copy happened to be on disk.
        previous = self.light("2026-09-18T01:00:00Z", passed=True)
        fresh = self.light("2026-09-18T01:00:00Z", passed=False)
        self.assertFalse(downtimer.newer_of(fresh, previous)["passed"])

    def test_no_previous_verdict_is_simply_the_fresh_one(self):
        fresh = self.light("2026-09-18T01:00:00Z", passed=False)
        self.assertIs(downtimer.newer_of(fresh, None), fresh)

    def test_an_undated_verdict_cannot_be_shown_to_be_older(self):
        # Refusing a write on a stamp nobody can read would strand the light for ever.
        previous = self.light("2026-09-18T02:00:00Z", passed=True)
        fresh = self.light("", passed=False)
        self.assertFalse(downtimer.newer_of(fresh, previous)["passed"])
