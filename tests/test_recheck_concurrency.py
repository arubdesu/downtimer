"""A scheduled light publishing around a re-check must not undo it, and must not be undone.

The lights run from LaunchAgents and the re-check from a button, so they meet. Three things can
go wrong and each is driven here deterministically, with the real lock and the light's real
publish path (`downtimer.publish_pass`):

- a light publishes while the re-check is measuring, so the measurement is stale;
- a light publishes while the re-check holds the lock, and must wait rather than interleave;
- a light publishes *after* the re-check, rebuilding the report from an artifact the re-check
  already measured past - which put a cleared row straight back until the light owning that
  artifact ran again.
"""

import contextlib
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock
from typing import Any, Callable, Dict, Generator, List, Optional, cast

import artifacts
import downtimer
import dtcommon
import resolution_model
import resolutions
from recheck_scenes import SCENARIOS, Scene, failure

# The categories whose re-check measures something `build_report` does not repeat.
REMEASURED = ("cli-tools", "git-repos", "mac-app-store", "unused-apps")


def light(key: str, *reasons: Dict[str, Any]) -> dtcommon.Light:
    """A light as its check returns it, freshly measured."""
    return dtcommon.make_light(
        key,
        key,
        not reasons,
        "; ".join(str(r["text"]) for r in reasons) or "fine",
        [],
        [cast(dtcommon.LightFailure, reason) for reason in reasons],
    )


def another_light(category: str) -> str:
    """A light that does not own `category`, as the one finishing its scheduled run."""
    owner = resolution_model.LIGHT_BY_CATEGORY[category]
    return "git" if owner != "git" else "apple"


def light_publishes(scene: Scene, *fresh: dtcommon.Light) -> None:
    """One scheduled pass landing: `publish_pass`, with its lock, merge and report rebuild."""
    with unittest.mock.patch.object(downtimer, "publish_dependency_manifest", lambda *_: None):
        _, stop = downtimer.publish_pass(
            scene.status_path, scene.config, list(fresh), dtcommon.utc_now()
        )
    assert stop is None, stop


class ConcurrencyCase(unittest.TestCase):
    templates = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # Each repository a scene asks for is built here once and copied into every scene.
        cls.templates = tempfile.mkdtemp(prefix="downtimer-race-templates-")
        cls.addClassCleanup(shutil.rmtree, cls.templates, True)

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-race-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def scene(self, name: str) -> Scene:
        root = os.path.join(self.root, name)
        os.makedirs(root)
        return Scene(root, self.templates)

    @contextlib.contextmanager  # a context manager, so the wrapper is removed with the block
    def measuring_with(
        self, before_each: Callable[[int], None]
    ) -> Generator[List[int], None, None]:
        """`recheck_category`, with `before_each(attempt)` run as the measurement starts."""
        real = resolutions.recheck_category
        attempts: List[int] = []

        def measuring(*arguments: Any, **keywords: Any) -> Any:
            attempts.append(len(attempts) + 1)
            before_each(len(attempts))
            return real(*arguments, **keywords)

        with unittest.mock.patch.object(resolutions, "recheck_category", measuring):
            yield attempts


class ALightLandingMidMeasurement(ConcurrencyCase):
    def test_the_recheck_measures_again_and_the_lights_new_reason_survives(self) -> None:
        scenario = SCENARIOS["cli-tools"]
        scene = self.scene("mid-measurement")
        with scene.isolated():
            scenario.build(scene)
            scenario.remedy(scene)

            def apple_lands(attempt: int) -> None:
                if attempt == 1:
                    light_publishes(scene, light("apple", failure("fixture_new_reason")))

            with self.measuring_with(apple_lands) as attempts:
                code, outcome, output = scene.recheck("cli-tools")
            self.assertEqual(attempts, [1, 2], "the collision must force a fresh measurement")
            self.assertEqual((code, outcome["outcome"]), (0, "cleared"), output)
            self.assertEqual(scene.rows("cli-tools"), [])
            self.assertTrue(scene.light("thirdparty")["passed"], "the closure was lost")
            apple = scene.light("apple")
            self.assertFalse(apple["passed"], "the light's newer verdict was overwritten")
            self.assertEqual([r["reason"] for r in apple["failures"]], ["fixture_new_reason"])

    def test_the_artifact_rewritten_mid_measurement_forces_a_fresh_one(self) -> None:
        # The light's check stage writes its artifact before it publishes anything, so a
        # changed mac-app-store.json alone is already a newer view than the one being measured.
        scenario = SCENARIOS["mac-app-store"]
        scene = self.scene("artifact-moved")
        with scene.isolated():
            scenario.build(scene)
            scenario.remedy(scene)
            artifact = os.path.join(scene.support, resolutions.MAC_APP_STORE_FILENAME)

            def apple_rewrites_its_records(attempt: int) -> None:
                if attempt == 1:
                    with open(artifact) as handle:
                        payload = json.load(handle)
                    artifacts.publish(artifact, payload["schema"], payload)

            with self.measuring_with(apple_rewrites_its_records) as attempts:
                code, _, output = scene.recheck("mac-app-store")
            self.assertEqual(attempts, [1, 2], output)
            self.assertEqual(code, 0, output)

    def test_a_report_that_never_holds_still_is_unknown_and_publishes_nothing(self) -> None:
        scenario = SCENARIOS["cli-tools"]
        scene = self.scene("never-still")
        with scene.isolated():
            scenario.build(scene)
            scenario.remedy(scene)

            def git_keeps_landing(attempt: int) -> None:
                del attempt
                light_publishes(scene, light("git"))

            with self.measuring_with(git_keeps_landing) as attempts:
                code, outcome, output = scene.recheck("cli-tools")
                snapshot = scene.snapshot()
            self.assertEqual(len(attempts), resolutions.RECHECK_ATTEMPTS)
            self.assertEqual((code, outcome["outcome"]), (2, "unknown"), output)
            self.assertIn("kept changing", outcome["note"])
            self.assertIsNone(outcome["light_passed"])
            self.assertTrue(scene.rows("cli-tools"), "nothing may be published as cleared")
            self.assertFalse(scene.light("thirdparty")["passed"])
            self.assertEqual(scene.snapshot(), snapshot, "the last light's publish stands")


class ARetriedRecheckSharesOneWalkBudget(ConcurrencyCase):
    def test_the_second_attempt_spends_what_the_first_left(self) -> None:
        # Each attempt made its own 40 seconds, so two walks could outlast the app's 60.
        scenario = SCENARIOS["reference-clones"]
        scene = self.scene("retry-budget")
        budgets: List[Any] = []
        real = resolutions.build_report

        def building(*arguments: Any, **keywords: Any) -> Any:
            budgets.append(keywords.get("walk_budget"))
            return real(*arguments, **keywords)

        with scene.isolated():
            scenario.build(scene)

            def git_lands_once(attempt: int) -> None:
                if attempt == 1:
                    light_publishes(scene, light("apple"))

            with (
                self.measuring_with(git_lands_once) as attempts,
                unittest.mock.patch.object(resolutions, "build_report", building),
            ):
                scene.recheck("reference-clones")
        self.assertEqual(attempts, [1, 2])
        # The light landing rebuilds the report too, with no walk budget of its own.
        given = [budget for budget in budgets if budget is not None]
        self.assertEqual(len(given), 2, budgets)
        self.assertIs(given[0], given[1])


class ALightLandingWhileTheRecheckHoldsTheLock(ConcurrencyCase):
    def test_the_light_waits_for_the_lock_and_publishes_after(self) -> None:
        scenario = SCENARIOS["mac-app-store"]
        scene = self.scene("held-lock")
        order: List[str] = []
        guard = threading.Lock()
        light_waiting = threading.Event()
        holder: Dict[str, Optional[threading.Thread]] = {"thread": None}
        real_lock = artifacts.state_lock
        real_load = artifacts.load
        real_write = artifacts.write_json_atomically

        def who() -> str:
            return "recheck" if threading.current_thread() is threading.main_thread() else "light"

        def note(step: str) -> None:
            with guard:
                order.append("{}:{}".format(step, who()))

        @contextlib.contextmanager
        def watched_lock(status_path: str) -> Generator[str, None, None]:
            if who() == "light":
                light_waiting.set()
            with real_lock(status_path) as error:
                note("locked")
                try:
                    yield error
                finally:
                    # Noted while still held: after the block the other thread may already
                    # have the lock, and its note could land first.
                    note("releasing")

        def scheduled_git_run() -> None:
            light_publishes(scene, light("git"))

        def watched_load(path: str, schema: int) -> Any:
            if who() == "recheck" and path == scene.report_path and holder["thread"] is None:
                # The re-check holds the lock and is about to read the report it will merge
                # into. A scheduled light finishing now has to wait for it, and gets the time
                # to interleave if nothing stops it.
                thread = threading.Thread(target=scheduled_git_run)
                holder["thread"] = thread
                thread.start()
                self.assertTrue(light_waiting.wait(10), "the light never reached the lock")
                time.sleep(0.3)
            note("read " + os.path.basename(path))
            return real_load(path, schema)

        # One seam for every artifact: `publish` writes through it too, and so does the status
        # file, so patching `publish` beside it would note each report twice.
        def watched_write(path: str, document: Any, *args: Any, **kwargs: Any) -> str:
            note("published " + os.path.basename(path))
            return real_write(path, document, *args, **kwargs)

        with scene.isolated():
            scenario.build(scene)
            scenario.remedy(scene)
            with (
                unittest.mock.patch.object(artifacts, "state_lock", watched_lock),
                unittest.mock.patch.object(artifacts, "load", watched_load),
                unittest.mock.patch.object(artifacts, "write_json_atomically", watched_write),
            ):
                code, outcome, output = scene.recheck("mac-app-store")
                thread = holder["thread"]
                self.assertIsNotNone(thread)
                assert thread is not None
                thread.join(30)
            self.assertFalse(thread.is_alive())
            self.assertEqual((code, outcome["outcome"]), (0, "cleared"), output)
            released = order.index("releasing:recheck")
            self.assertLess(released, order.index("locked:light"), order)
            # Without this the next assertion passes on a seam that never saw the light write.
            self.assertIn("published status.json:light", order, order)
            self.assertNotIn(
                "published status.json:light", order[:released], "the light interleaved"
            )
            self.assertEqual(scene.rows("mac-app-store"), [], "the light put the row back")
            self.assertTrue(scene.light("apple")["passed"], "the closure was lost")
            self.assertTrue(scene.light("git")["passed"])


class ALightLandingAfterTheRecheck(ConcurrencyCase):
    def test_the_next_light_to_publish_does_not_put_a_cleared_row_back(self) -> None:
        for category in REMEASURED:
            with self.subTest(category=category):
                scenario = SCENARIOS[category]
                scene = self.scene("after-" + category)
                with scene.isolated():
                    scenario.build(scene)
                    scenario.remedy(scene)
                    code, _, output = scene.recheck(category)
                    self.assertEqual(code, 0, output)
                    light_publishes(scene, light(another_light(category)))
                    self.assertEqual(scene.rows(category), [], "rebuilt from a stale artifact")
                    owner = resolution_model.LIGHT_BY_CATEGORY[category]
                    self.assertTrue(scene.light(owner)["passed"])

    def test_a_cleared_item_stays_cleared_while_the_rest_come_back_as_they_were(self) -> None:
        scenario = SCENARIOS["git-repos"]
        scene = self.scene("after-item")
        with scene.isolated():
            scenario.build(scene)
            first, last = scenario.items(scene)
            scenario.remedy_item(scene, first)
            code, _, output = scene.recheck("git-repos", first)
            self.assertEqual(code, 0, output)
            light_publishes(scene, light("apple"))
            listed = [entry["path"] for row in scene.rows("git-repos") for entry in row["items"]]
            self.assertEqual(listed, [last])
            self.assertFalse(scene.light("git")["passed"], "one repo is still off its default")

    def test_the_light_that_owns_the_artifact_measures_again_and_is_believed(self) -> None:
        scenario = SCENARIOS["mac-app-store"]
        scene = self.scene("owner-reruns")
        with scene.isolated():
            scenario.build(scene)
            scenario.remedy(scene)
            code, _, output = scene.recheck("mac-app-store")
            self.assertEqual(code, 0, output)
            # Light 1 runs again and Apple has shipped another release since.
            records = os.path.join(scene.support, resolutions.MAC_APP_STORE_FILENAME)
            with open(records) as handle:
                payload = json.load(handle)
            for app in payload["apps"]:
                app["version"], app["store_version"] = "1.1", "1.2"
            artifacts.publish(records, payload["schema"], payload)
            light_publishes(scene, light("apple", failure("store_apps_outdated", "mac-app-store")))
            self.assertEqual(len(scene.rows("mac-app-store")), 1)
            with open(scene.report_path) as handle:
                report = json.load(handle)
            self.assertNotIn(resolutions.CLEARANCES_KEY, report, "a retired record lingered")


if __name__ == "__main__":
    unittest.main()
