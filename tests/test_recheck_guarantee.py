"""*Re-check This*, checked against what the operator presses it for.

The button is pressed almost every time because something was just done, so a row that does not
clear afterwards reads as the button not working - and a row that clears when nothing was done,
or a light that turns green with work still outstanding, is worse than either. Every
re-checkable category is driven end to end here, through `resolutions.main`, against a scratch
support directory and a scene that answers every question the daemon would otherwise ask the
Mac running the suite:

- C1: the remedy was applied - exit 0, the category's rows are gone, its reasons are closed.
- C2: the light passes when that was its last open reason, and not while another is open.
- C3: one item at a time, down to the last, which then behaves as C1 does.
- C4: nothing was done - exit 1 with the rows unchanged and the note naming what is open.
- C5: the re-check could not look - exit 2, and neither published document changes.
- C6: a category that needs its light - exit 2, never 0.
- C8: a re-checkable category without C1, C4 and C5 coverage fails here by name.
- C9: re-checking a category already cleared - exit 0, and nothing on disk changes.
"""

import contextlib
import datetime
import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, Generator, List, Tuple

import app_usage
import artifacts
import categories
import checks_autopkg
import checks_git
import cli_removal
import cli_tools
import dtcommon
import override_trust
import recheck_scenes
import resolution_model
import resolutions
import team_managed
from recheck_scenes import SCENARIOS, Scenario, Scene, failure

CLEARED = resolutions.RECHECK_CLEARED
OPEN = resolutions.RECHECK_OPEN
UNKNOWN = resolutions.RECHECK_UNKNOWN


@contextlib.contextmanager  # a context manager, so the refusal ends with the block it covers
def lock_refused() -> Generator[None, None, None]:
    """`artifacts.state_lock` failing the way a read-only support directory makes it fail."""

    @contextlib.contextmanager
    def refusing(status_path: str) -> Generator[str, None, None]:
        yield "{}.lock: Read-only file system".format(status_path)

    with unittest.mock.patch.object(artifacts, "state_lock", refusing):
        yield


def comparable(rows: List[Dict[str, Any]]) -> List[Tuple[Any, ...]]:
    """The parts of a row a re-check may not change when nothing was done."""
    return [
        (
            row["title"],
            row["count"],
            row["blocks_light"],
            [(entry["name"], entry["path"]) for entry in row["items"]],
        )
        for row in rows
    ]


class SceneCase(unittest.TestCase):
    templates = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # Each repository a scene asks for is built here once and copied into every scene.
        cls.templates = tempfile.mkdtemp(prefix="downtimer-recheck-templates-")
        cls.addClassCleanup(shutil.rmtree, cls.templates, True)

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-recheck-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def new_scene(self, name: str) -> Scene:
        root = os.path.join(self.root, name.replace(" ", "-"))
        os.makedirs(root)
        return Scene(root, self.templates)

    def assert_reasons_settled(self, scene: Scene, category: str) -> None:
        """Every reason naming `category` is closed unless another category it names still
        has blocking work, and every light passes exactly when it has no reason left."""
        blocking = scene.blocking_categories()
        for light_key, reason in scene.reasons_naming(category):
            others = [part for part in str(reason["category"]).split(",") if part != category]
            self.assertTrue(
                any(part in blocking for part in others),
                "{} still fails for {} with nothing left blocking it".format(
                    light_key, reason["reason"]
                ),
            )
        for light_key in categories.LIGHT_KEYS:
            light = scene.light(light_key)
            self.assertEqual(
                bool(light["passed"]),
                not light["failures"],
                "{} disagrees with its own reasons".format(light_key),
            )


class C1TheRemedyClearsTheRow(SceneCase):
    def test_every_category_clears_once_its_remedy_is_applied(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            with self.subTest(category=category):
                scene = self.new_scene(category)
                with scene.isolated():
                    scenario.build(scene)
                    self.assertTrue(scene.rows(category), "the fixture has to start with a row")
                    scenario.remedy(scene)
                    code, outcome, output = scene.recheck(category)
                    self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
                    self.assertEqual(scene.rows(category), [], output)
                    self.assertEqual(outcome["open_rows"], 0)
                    self.assert_reasons_settled(scene, category)


class C2UnblockingAndNoOverClearing(SceneCase):
    def test_the_light_passes_when_the_category_held_its_last_reason(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            scene = self.new_scene(category)
            with scene.isolated():
                scenario.build(scene)
                failed = [key for key, light in scene.lights.items() if not light["passed"]]
                if not failed:
                    continue  # nothing fails for an optional category; C2b still covers it
                with self.subTest(category=category):
                    scenario.remedy(scene)
                    _, outcome, output = scene.recheck(category)
                    for light_key in failed:
                        light = scene.light(light_key)
                        shared_and_still_owed = any(
                            part in scene.blocking_categories()
                            for _, reason in scene.reasons_naming(category)
                            for part in str(reason["category"]).split(",")
                        )
                        if shared_and_still_owed:
                            # The remedy moved the work, it did not finish it: see
                            # `test_repo_add_alone_leaves_the_override_owed`.
                            self.assertFalse(light["passed"], output)
                            continue
                        self.assertTrue(light["passed"], output)
                    owner = resolution_model.LIGHT_BY_CATEGORY[category]
                    self.assertEqual(outcome["light"], owner)
                    self.assertIsInstance(outcome["light_passed"], bool)
                    status, _ = artifacts.load(scene.status_path, resolutions.STATUS_SCHEMA)
                    self.assertEqual(
                        status["all_pass"], all(light["passed"] for light in status["lights"])
                    )

    def test_another_open_reason_keeps_the_light_failing(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            with self.subTest(category=category):
                scene = self.new_scene(category)
                with scene.isolated():
                    owner = resolution_model.LIGHT_BY_CATEGORY[category]
                    scene.fail(owner, failure(recheck_scenes.UNCLOSABLE))
                    scenario.build(scene)
                    scenario.remedy(scene)
                    code, outcome, output = scene.recheck(category)
                    self.assertEqual(code, 0, output)
                    light = scene.light(owner)
                    self.assertFalse(light["passed"], "a re-check cleared a reason it never saw")
                    still = [reason["reason"] for reason in light["failures"]]
                    self.assertIn(recheck_scenes.UNCLOSABLE, still)
                    self.assertIs(outcome["light_passed"], False)
                    self.assertGreaterEqual(outcome["light_reasons_open"], 1)
                    self.assert_reasons_settled(scene, category)

    def test_repo_add_alone_leaves_the_override_owed(self) -> None:
        # `apps_not_ready` names both halves. Adding the repo answers one of them and turns the
        # app into one that needs an override, so the light must not pass on the strength of the
        # half that was looked at.
        scene = self.new_scene("repo-add")
        with scene.isolated():
            SCENARIOS["autopkg-repos"].build(scene)
            scene.add_recipe_repo("fixture-recipes")
            code, outcome, output = scene.recheck("autopkg-repos")
            self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
            self.assertEqual(scene.rows("autopkg-repos"), [])
            owed = scene.rows("autopkg-overrides")
            self.assertEqual([entry["name"] for row in owed for entry in row["items"]], ["Foo"])
            self.assertFalse(scene.light("thirdparty")["passed"], output)
            self.assertIs(outcome["light_passed"], False)

            scene.make_override("Foo.install")
            code, outcome, output = scene.recheck("autopkg-overrides")
            self.assertEqual(code, 0, output)
            self.assertTrue(scene.light("thirdparty")["passed"], output)
            self.assertIs(outcome["light_passed"], True)
            self.assertEqual(outcome["light_reasons_open"], 0)

    def test_a_dependency_reason_is_not_closed_by_a_different_categorys_recheck(self) -> None:
        # Dependency rows are filed under apple; the reason is git's. Counting only git's own
        # rows as blocking closed "git is unusable" on any git-repos re-check.
        scene = self.new_scene("dependency-held")
        with scene.isolated():
            scene.dependency_verdicts["git"] = (False, "git: below its floor")
            scene.fail("git", failure("dependency_unusable", "dependencies"))
            SCENARIOS["git-repos"].build(scene)
            SCENARIOS["git-repos"].remedy(scene)
            code, _, output = scene.recheck("git-repos")
            self.assertEqual(code, 0, output)
            reasons = [reason["reason"] for reason in scene.light("git")["failures"]]
            self.assertEqual(reasons, ["dependency_unusable"], output)

            scene.dependency_verdicts["git"] = (True, "git: fine")
            code, outcome, output = scene.recheck("dependencies")
            self.assertEqual(code, 0, output)
            self.assertTrue(scene.light("git")["passed"], "the light that needed it never heard")
            self.assertEqual(outcome["light"], "apple", "the owner is still reported as owner")

    def test_a_reason_whose_rows_were_never_derived_is_not_closed(self) -> None:
        # Pin rows exist only for repos ticked in the Tools column. With none ticked, a reason a
        # status.json still files under terraform meets "no terraform row", which is silence.
        scene = self.new_scene("pins-unexamined")
        with scene.isolated():
            scene.fail("git", failure("terraform_reason", "terraform"))
            SCENARIOS["git-repos"].build(scene)
            SCENARIOS["git-repos"].remedy(scene)
            code, _, output = scene.recheck("git-repos")
            self.assertEqual(code, 0, output)
            reasons = [reason["reason"] for reason in scene.light("git")["failures"]]
            self.assertEqual(reasons, ["terraform_reason"], output)

    def test_a_verdict_without_reasons_is_retired_only_once_nothing_blocks(self) -> None:
        # A status.json from before reasons existed: nothing maps to a row, so the verdict is
        # marked superseded - but only once the category asked about has nothing blocking, or
        # the square would draw unknown with the work still listed beside it.
        scene = self.new_scene("legacy")
        with scene.isolated():
            SCENARIOS["cli-tools"].build(scene)
            status, _ = artifacts.load(scene.status_path, resolutions.STATUS_SCHEMA)
            for light in status["lights"]:
                light.pop("failures")
            artifacts.publish(scene.status_path, resolutions.STATUS_SCHEMA, status)
            code, _, output = scene.recheck("cli-tools")
            self.assertEqual(code, 1, output)
            self.assertNotIn("verdict_superseded", scene.light("thirdparty"), output)
            SCENARIOS["cli-tools"].remedy(scene)
            code, outcome, output = scene.recheck("cli-tools")
            self.assertEqual(code, 0, output)
            self.assertIn("verdict_superseded", scene.light("thirdparty"), output)
            self.assertFalse(scene.light("thirdparty")["passed"], "retired is not passed")
            self.assertEqual(outcome["light_reasons_open"], 1)

    def test_an_opted_in_unrecipeable_reason_is_held_by_its_rows(self) -> None:
        # Under AutopkgUnrecipeableAppsFail the light fails for these apps, so their rows have
        # to block - or any third-party re-check closes the reason with every app still there.
        scene = self.new_scene("unrecipeable")
        with scene.isolated():
            scene.config["autopkg"]["unrecipeable_apps_fail"] = True
            SCENARIOS["autopkg-recipes"].build(scene)
            scene.fail("thirdparty", failure("apps_unrecipeable", "autopkg-recipes"))
            SCENARIOS["cli-tools"].build(scene)
            SCENARIOS["cli-tools"].remedy(scene)
            code, _, output = scene.recheck("cli-tools")
            self.assertEqual(code, 0, output)
            reasons = [reason["reason"] for reason in scene.light("thirdparty")["failures"]]
            self.assertEqual(reasons, ["apps_unrecipeable"], output)
            self.assertTrue(all(row["blocks_light"] for row in scene.rows("autopkg-recipes")))


class C3OneItemAtATime(SceneCase):
    def test_each_item_clears_alone_and_the_last_one_closes_the_category(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            scene = self.new_scene(category)
            with scene.isolated():
                scenario.build(scene)
                paths = scenario.items(scene)
                if not paths:
                    continue
                with self.subTest(category=category):
                    first, last = paths[0], paths[-1]
                    code, outcome, output = scene.recheck(category, last)
                    self.assertEqual((code, outcome["outcome"]), (1, OPEN), output)

                    scenario.remedy_item(scene, first)
                    code, outcome, output = scene.recheck(category, first)
                    self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
                    listed = [
                        entry["path"] for row in scene.rows(category) for entry in row["items"]
                    ]
                    self.assertNotIn(first, listed)
                    self.assertIn(last, listed, "clearing one item took another with it")
                    self.assertGreaterEqual(outcome["open_rows"], 1)
                    for row in scene.rows(category):
                        self.assertTrue(row["title"].startswith(str(row["count"])), row["title"])
                    owner_reasons = scene.reasons_naming(category)
                    if any(not light["passed"] for light in scene.lights.values()):
                        self.assertTrue(owner_reasons, "a reason closed with an item still open")

                    scenario.remedy_item(scene, last)
                    code, outcome, output = scene.recheck(category, last)
                    self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
                    self.assertEqual(scene.rows(category), [])
                    self.assertEqual(outcome["open_rows"], 0)
                    self.assert_reasons_settled(scene, category)
                    for light_key, light in scene.lights.items():
                        if not light["passed"]:
                            self.assertTrue(scene.light(light_key)["passed"], output)


class C4NothingWasDone(SceneCase):
    def test_an_unremedied_finding_reads_open_and_says_what_is_open(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            with self.subTest(category=category):
                scene = self.new_scene(category)
                with scene.isolated():
                    scenario.build(scene)
                    rows_before = comparable(scene.rows(category))
                    lights_before = {key: scene.light(key)["passed"] for key in scene.lights}
                    snapshot = scene.snapshot()
                    code, outcome, output = scene.recheck(category)
                    if scenario.unremedied == UNKNOWN:
                        self.assertTrue(scenario.unremedied_because)
                        self.assertEqual((code, outcome["outcome"]), (2, UNKNOWN), output)
                        self.assertEqual(scene.snapshot(), snapshot)
                        continue
                    self.assertEqual((code, outcome["outcome"]), (1, OPEN), output)
                    self.assertEqual(comparable(scene.rows(category)), rows_before)
                    self.assertIn("still open: ", outcome["note"])
                    for row in scene.rows(category):
                        self.assertIn(row["title"], outcome["note"], "the note names the row")
                    self.assertGreaterEqual(outcome["open_rows"], 1)
                    for key, passed in lights_before.items():
                        self.assertEqual(scene.light(key)["passed"], passed, key)


class C5CouldNotLook(SceneCase):
    def test_every_blindfold_leaves_both_documents_untouched(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            for mode, blind in sorted(scenario.blindfolds().items()):
                with self.subTest(category=category, mode=mode):
                    scene = self.new_scene("{}-{}".format(category, mode))
                    with scene.isolated():
                        scenario.build(scene)
                        # Remedied first, so a re-check that ignored the blindfold would clear.
                        scenario.remedy(scene)
                        blind(scene)
                        snapshot = scene.snapshot()
                        code, outcome, output = scene.recheck(category)
                        self.assertEqual((code, outcome["outcome"]), (2, UNKNOWN), output)
                        self.assertIn("nothing was verified", outcome["note"])
                        self.assertIsNone(outcome["light_passed"])
                        self.assertEqual(scene.snapshot(), snapshot)

    def test_a_refused_lock_leaves_both_documents_untouched(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            with self.subTest(category=category):
                scene = self.new_scene(category)
                with scene.isolated():
                    scenario.build(scene)
                    scenario.remedy(scene)
                    snapshot = scene.snapshot()
                    with lock_refused():
                        code, outcome, output = scene.recheck(category)
                    if scenario.unremedied == UNKNOWN and code == 2 and "lock" not in output:
                        self.fail("the lock was never reached: {}".format(output))
                    self.assertEqual((code, outcome["outcome"]), (2, UNKNOWN), output)
                    self.assertIsNone(outcome["light_passed"])
                    self.assertEqual(scene.snapshot(), snapshot)

    def recipe_repo_behind(self, scene: Scene) -> str:
        """A recipe repo the light compared against its remote and found behind."""
        parent = os.path.join(scene.root, "AutoPkg", "RecipeRepos")
        path = scene.repository("com.github.autopkg.alpha-recipes", parent, branch="main")
        scene.inspect_into_records([path], {path: "0" * 40})
        scene.fail("git", failure("repos_need_attention", "git-repos"))
        scene.publish_light_view()
        self.assertTrue(scene.rows("git-repos"), "the light saw it behind its remote")
        return path

    def test_an_unreachable_remote_is_unknown_and_a_reachable_one_answers(self) -> None:
        # A recipe repo's row says it is behind its remote, and only the remote's tip says so.
        # Kept on screen but reported as unknown while nobody can ask; measured once it answers.
        scene = self.new_scene("offline")
        with scene.isolated():
            path = self.recipe_repo_behind(scene)
            snapshot = scene.snapshot()
            code, outcome, output = scene.recheck("git-repos")
            self.assertEqual((code, outcome["outcome"]), (2, UNKNOWN), output)
            self.assertIn("could not be compared with their remote", outcome["note"])
            self.assertEqual(scene.snapshot(), snapshot)

            # `autopkg repo-update` brought the checkout level with what the remote now says.
            scene.remote_tips[path] = scene.git(path, "rev-parse", "HEAD").strip()
            code, outcome, output = scene.recheck("git-repos")
            self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
            self.assertTrue(scene.light("git")["passed"])

    def test_a_remote_that_answers_ahead_of_the_checkout_reads_open(self) -> None:
        scene = self.new_scene("still-behind")
        with scene.isolated():
            path = self.recipe_repo_behind(scene)
            scene.remote_tips[path] = "f" * 40
            code, outcome, output = scene.recheck("git-repos")
            self.assertEqual((code, outcome["outcome"]), (1, OPEN), output)
            self.assertFalse(scene.light("git")["passed"])

    def test_with_the_remote_comparison_off_a_recipe_repo_is_judged_as_the_light_judges_it(
        self,
    ) -> None:
        # TTL 0 means the light never asks remotes and goes by fetch age, so an absent tip is
        # not "unmeasured" - it was never going to exist.
        directory = os.path.join(self.root, "AutoPkg", "RecipeRepos", "com.github.autopkg.x")
        os.makedirs(os.path.join(directory, ".git"))
        self.assertTrue(resolutions.recipe_repo_unmeasured(directory, {}, {}))
        self.assertFalse(
            resolutions.recipe_repo_unmeasured(directory, {"git": {"remote_tip_ttl_hours": 0}}, {})
        )
        with (
            unittest.mock.patch.object(
                checks_git, "inspect_repo", return_value=([], "", {})
            ) as inspected,
            unittest.mock.patch.object(
                checks_git, "classify_repo", return_value=checks_git.CLASS_CLEAN
            ),
        ):
            still = resolutions.repo_still_offends(
                directory, recheck_scenes.GIT, {"git": {"remote_tip_ttl_hours": 0}}, {}
            )
        self.assertFalse(still)
        self.assertEqual(inspected.call_count, 1, "inspected by fetch age, as the light does")


class C5bTheReportSaysAnArtifactDidNotRead(SceneCase):
    """The report build answers an unreadable artifact as the re-check does: not with no rows.
    `artifacts.rows` read a torn or future-schema file as empty, so a failing light's blocking
    rows went from the window while the light still failed for them."""

    def test_an_artifact_at_a_foreign_schema_is_one_blocking_row_saying_so(self) -> None:
        checked = 0
        for category, scenario in sorted(SCENARIOS.items()):
            if category not in resolutions.RECHECK_BACKING:
                continue
            with self.subTest(category=category):
                scene = self.new_scene("unreadable-" + category)
                with scene.isolated():
                    scenario.build(scene)
                    path, _, _ = resolutions.backing_artifact(
                        category, scene.config, scene.status_path
                    )
                    recheck_scenes.rewrite_schema(path, 99)
                    report = resolutions.build_report(scene.config, scene.status_path)
                rows = [row for row in report["resolutions"] if row["category"] == category]
                self.assertEqual(
                    [row["title_key"] for row in rows], ["report.backing-unreadable"], category
                )
                owner = resolution_model.LIGHT_BY_CATEGORY[category]
                failing = (
                    any(
                        reason["category"] == category
                        for _, reason in scene.reasons_naming(category)
                    )
                    and not scene.light(owner)["passed"]
                )
                self.assertEqual(rows[0]["blocks_light"], failing, category)
                self.assertNotIn(category, report["checked"])
                checked += 1
        self.assertGreater(checked, 10, "the scenarios reached the artifact-backed categories")

    def test_the_foreign_schema_cases_hold_on_a_mac_with_pkgutil(self) -> None:
        # host_guard points `PKGUTIL` nowhere; outside it, on any Mac, the CLI items asked
        # `pkgutil --file-info`, which the scene did not script, and the CLI cases failed.
        present = os.path.join(self.root, "pkgutil-present")
        with open(present, "w"):
            pass
        with unittest.mock.patch.object(cli_removal, "PKGUTIL", present):
            self.test_an_artifact_at_a_foreign_schema_is_one_blocking_row_saying_so()

    def torn_report(self, scene: Scene, filename: str) -> Dict[str, Any]:
        with open(os.path.join(scene.support, filename), "w") as handle:
            handle.write("{torn")
        return resolutions.build_report(scene.config, scene.status_path)

    def test_a_reason_naming_several_categories_keeps_the_row_blocking(self) -> None:
        scene = self.new_scene("unreadable-joined")
        with scene.isolated():
            scene.fail("git", failure("fixture_reason", "cli-tools,git-repos"))
            scene.publish_light_view()
            report = self.torn_report(scene, resolutions.GIT_RECORDS_FILENAME)
        rows = [row for row in report["resolutions"] if row["category"] == "git-repos"]
        self.assertEqual([row["blocks_light"] for row in rows], [True])

    def test_an_app_store_file_of_the_wrong_shape_is_a_row_not_a_failed_report(self) -> None:
        # The App Store resolver read the file before the shared reader did: a root array or
        # `"apps": null` raised in build_report, and the whole report kept its earlier copy.
        for body in ("[]", json.dumps({"schema": 1, "apps": None, "grace_days": 3})):
            with self.subTest(body=body):
                scene = self.new_scene("unreadable-store-" + str(len(body)))
                with scene.isolated():
                    scene.publish_light_view()
                    with open(
                        os.path.join(scene.support, resolutions.MAC_APP_STORE_FILENAME), "w"
                    ) as handle:
                        handle.write(body)
                    report = resolutions.build_report(scene.config, scene.status_path)
                rows = [row for row in report["resolutions"] if row["category"] == "mac-app-store"]
                self.assertEqual([row["title_key"] for row in rows], ["report.backing-unreadable"])

    def test_an_app_store_grace_that_is_no_finite_number_is_none(self) -> None:
        # `int()` of NaN or of 1e999, which JSON reads as infinity, raised in build_report.
        for grace in ("NaN", "1e999"):
            with self.subTest(grace=grace):
                scene = self.new_scene("store-grace-" + grace)
                with scene.isolated():
                    scene.publish_light_view()
                    with open(
                        os.path.join(scene.support, resolutions.MAC_APP_STORE_FILENAME), "w"
                    ) as handle:
                        handle.write('{"schema": 1, "apps": [], "grace_days": ' + grace + "}")
                    resolutions.build_report(scene.config, scene.status_path)

    def test_a_snoozed_light_keeps_the_row_blocking(self) -> None:
        # A snooze sets `passed`, so the stand-in row read the snoozed light as passing, stopped
        # blocking, and left the snoozed reason with no blocking row to cover it.
        scene = self.new_scene("unreadable-snoozed")
        with scene.isolated():
            scene.fail("git", failure("fixture_reason", "git-repos"))
            scene.publish_light_view()
            with open(scene.status_path) as handle:
                status = json.load(handle)
            for light in status["lights"]:
                if light["key"] == "git":
                    light["passed"] = True
                    light["snoozed"] = True
            with open(scene.status_path, "w") as handle:
                json.dump(status, handle)
            with open(os.path.join(scene.support, resolutions.GIT_RECORDS_FILENAME), "w") as handle:
                handle.write("{torn")
            rows = resolutions.unreadable_backing_rows(scene.config, scene.status_path)
        self.assertEqual(
            [row["blocks_light"] for row in rows if row["category"] == "git-repos"], [True]
        )

    def test_a_row_not_read_from_the_artifact_stays(self) -> None:
        scene = self.new_scene("unreadable-independent")
        kept = resolution_model.make_resolution(
            category="autopkg-repos",
            tier=resolution_model.TIER_ONE_COMMAND,
            key="autopkg-repos.search-path-gone",
            detail="from autopkg's preferences",
            count=1,
            command="true",
        )
        with (
            scene.isolated(),
            unittest.mock.patch.object(resolutions, "resolve_autopkg_repo_drift", lambda: [kept]),
        ):
            scene.publish_light_view()
            map_path, _, _ = resolutions.backing_artifact(
                "autopkg-repos", scene.config, scene.status_path
            )
            with open(map_path, "w") as handle:
                handle.write("{torn")
            report = resolutions.build_report(scene.config, scene.status_path)
        # A sorted list of the autopkg-repos rows' keys.
        keys = sorted(
            row["title_key"] for row in report["resolutions"] if row["category"] == "autopkg-repos"
        )
        self.assertEqual(keys, ["autopkg-repos.search-path-gone", "report.backing-unreadable"])

    def test_the_override_trust_rows_stay_beside_an_unreadable_recipe_map(self) -> None:
        scene = self.new_scene("unreadable-trust")
        # Comprehension: one row of each live trust key, as `override_trust.resolve` makes.
        trust = [
            resolution_model.make_resolution(
                category="autopkg-overrides",
                tier=resolution_model.TIER_ONE_COMMAND,
                key=key,
                detail="hashed from the override",
                count=1,
                command="true",
            )
            for key in (override_trust.DIFFERS_KEY, override_trust.UNKNOWN_KEY)
        ]
        with (
            scene.isolated(),
            # A lambda standing in for the trust resolver, whatever it is given.
            unittest.mock.patch.object(override_trust, "resolve", lambda *_, **__: trust),
        ):
            scene.publish_light_view()
            map_path, _, _ = resolutions.backing_artifact(
                "autopkg-overrides", scene.config, scene.status_path
            )
            with open(map_path, "w") as handle:
                handle.write("{torn")
            report = resolutions.build_report(scene.config, scene.status_path)
        # A sorted list of the autopkg-overrides rows' keys.
        keys = sorted(
            row["title_key"]
            for row in report["resolutions"]
            if row["category"] == "autopkg-overrides"
        )
        self.assertEqual(
            keys,
            sorted(
                [
                    override_trust.DIFFERS_KEY,
                    override_trust.UNKNOWN_KEY,
                    "report.backing-unreadable",
                ]
            ),
        )

    def test_unreadable_recipe_checks_are_a_row(self) -> None:
        scene = self.new_scene("unreadable-recipe-checks")
        with scene.isolated():
            scene.publish_light_view()
            report = self.torn_report(scene, "recipe-checks.json")
        keys = [
            row["title_key"] for row in report["resolutions"] if row["category"] == "autopkg-checks"
        ]
        self.assertEqual(keys, ["report.backing-unreadable"])

    def test_an_unreadable_team_managed_record_is_a_row_in_each_managers_category(self) -> None:
        scene = self.new_scene("unreadable-team-managed")
        with scene.isolated():
            # A recipe map that reads, which is what examines munki's category.
            scene.recipe_map([])
            scene.publish_light_view()
            report = self.torn_report(scene, team_managed.RECORDS_NAME)
        # A list comprehension of each team-managed category's row keys.
        found = {
            category: [
                row["title_key"] for row in report["resolutions"] if row["category"] == category
            ]
            for category in team_managed.CATEGORY_BY_MANAGER.values()
        }
        self.assertEqual(
            found,
            dict.fromkeys(team_managed.CATEGORY_BY_MANAGER.values(), ["report.backing-unreadable"]),
        )
        # Munki's category is examined by the recipe map, which reads; its records did not.
        for category in team_managed.CATEGORY_BY_MANAGER.values():
            self.assertNotIn(category, report["checked"])

    def test_a_file_backing_several_categories_is_read_once(self) -> None:
        scene = self.new_scene("unreadable-read-once")
        reads: List[str] = []
        real = resolutions.unreadable_document

        def counted(path: str, schema: int, key: str) -> str:
            reads.append(os.path.basename(path))
            return real(path, schema, key)

        with (
            scene.isolated(),
            unittest.mock.patch.object(resolutions, "unreadable_document", counted),
        ):
            scene.publish_light_view()
            with open(os.path.join(scene.support, resolutions.GIT_RECORDS_FILENAME), "w") as handle:
                handle.write("{torn")
            reads.clear()
            resolutions.unreadable_backing_rows(scene.config, scene.status_path)
        self.assertEqual(reads.count(resolutions.GIT_RECORDS_FILENAME), 1)


class C6ANeedsLightCategoryNeverReadsCleared(SceneCase):
    def test_every_needs_light_category_answers_unknown(self) -> None:
        for entry in categories.CATEGORIES:
            if entry["recheck"] != categories.RECHECK_NEEDS_LIGHT:
                continue
            category = entry["key"]
            with self.subTest(category=category):
                scene = self.new_scene(category)
                with scene.isolated():
                    scene.write_artifact(
                        "recipe-checks.json",
                        resolutions.RECIPE_CHECKS_SCHEMA,
                        {
                            "checks": [
                                {
                                    "app": "Foo",
                                    "recipe": "local.install.Foo",
                                    "installed_version": "1.0",
                                    "verdict": "update-available",
                                    "note": "/cache/Foo.dmg",
                                }
                            ],
                        },
                    )
                    scene.fail(entry["light"], failure("fixture_reason", category))
                    scene.publish_light_view()
                    snapshot = scene.snapshot()
                    for path in ("", "/cache/Foo.dmg"):
                        code, outcome, output = scene.recheck(category, path)
                        self.assertEqual((code, outcome["outcome"]), (2, UNKNOWN), output)
                        self.assertIn("needs a full light run", outcome["note"])
                        self.assertIsNone(outcome["light_passed"])
                        self.assertEqual(scene.snapshot(), snapshot)


def uncovered(entries: Tuple[Any, ...], scenarios: Dict[str, Scenario]) -> List[str]:
    """Every re-checkable category lacking C1, C4 or C5 coverage, by name, and every scenario
    left standing for a category that no longer exists."""
    missing: List[str] = []
    keys = {entry["key"] for entry in entries}
    for entry in entries:
        key = entry["key"]
        if entry["recheck"] == categories.RECHECK_NEEDS_LIGHT:
            continue  # C6 iterates the registry itself, so a new one is covered on arrival
        scenario = scenarios.get(key)
        if scenario is None:
            missing.append("{}: no scenario, so no C1, C4 or C5".format(key))
            continue
        for hook in ("build", "remedy"):
            if getattr(type(scenario), hook) is getattr(Scenario, hook):
                missing.append("{}: no {} (C1)".format(key, hook))
        if scenario.unremedied not in (OPEN, UNKNOWN) or (
            scenario.unremedied == UNKNOWN and not scenario.unremedied_because
        ):
            missing.append("{}: what an unremedied re-check answers is not argued (C4)".format(key))
        reads_an_artifact = (
            key in resolutions.RECHECK_BACKING
            or key in resolutions.RECIPE_MAP_CATEGORIES
            or key in resolutions.PIN_REPORT_SETTINGS
        )
        if reads_an_artifact and not scenario.blindfolds():
            missing.append("{}: reads an artifact and nothing makes it unreadable (C5)".format(key))
    missing += ["{}: scenario for no category".format(key) for key in sorted(set(scenarios) - keys)]
    return missing


class C8NoCategoryShipsWithoutCoverage(unittest.TestCase):
    def test_every_recheckable_category_is_covered(self) -> None:
        self.assertEqual(uncovered(categories.CATEGORIES, SCENARIOS), [])

    def test_a_new_category_without_a_scenario_is_named(self) -> None:
        invented = dict(categories.CATEGORIES[0], key="invented-category", recheck="live")
        self.assertEqual(
            uncovered(categories.CATEGORIES + (invented,), SCENARIOS),
            ["invented-category: no scenario, so no C1, C4 or C5"],
        )

    def test_a_scenario_missing_its_remedy_or_its_blindfold_is_named(self) -> None:
        class Careless(Scenario):
            category = "cli-tools"

            def build(self, scene: Scene) -> None:
                del scene

        found = uncovered(categories.CATEGORIES, dict(SCENARIOS, **{"cli-tools": Careless()}))
        self.assertEqual(
            found,
            [
                "cli-tools: no remedy (C1)",
                "cli-tools: reads an artifact and nothing makes it unreadable (C5)",
            ],
        )

    def test_every_recheckable_category_declares_what_it_reads(self) -> None:
        # `dependencies` is verified in-process and reads nothing it cannot re-measure, and
        # `autopkg-cache` walks the cache itself: a cache that does not list answers unknown, which
        # its scenario's blindfold proves. Any other category reaching here undeclared would
        # re-check as cleared with its input gone.
        undeclared = [
            entry["key"]
            for entry in categories.CATEGORIES
            if entry["recheck"] != categories.RECHECK_NEEDS_LIGHT
            and not resolutions.backing_artifact(entry["key"], {}, "/scratch/status.json")[1]
        ]
        self.assertEqual(undeclared, ["dependencies", "autopkg-cache"])


class C9ASecondRecheckChangesNothing(SceneCase):
    def test_rechecking_a_cleared_category_is_idempotent(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            with self.subTest(category=category):
                scene = self.new_scene(category)
                with scene.isolated():
                    scenario.build(scene)
                    scenario.remedy(scene)
                    code, _, output = scene.recheck(category)
                    self.assertEqual(code, 0, output)
                    snapshot = scene.snapshot()
                    # A later clock, so anything re-stamped on the way through shows up every
                    # run rather than only when the second happens to tick over.
                    with unittest.mock.patch.object(
                        dtcommon, "utc_stamp", return_value="2099-01-01T00:00:00Z"
                    ):
                        code, outcome, output = scene.recheck(category)
                    self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
                    self.assertEqual(scene.snapshot(), snapshot, "a no-op re-check rewrote a file")


class TheMirroredRepoReadingAgrees(unittest.TestCase):
    """`added_recipe_repos` mirrors `checks_autopkg.configured_repos`, which it cannot import."""

    def test_both_read_the_same_preferences_the_same_way(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            scene = Scene(root)
            present = scene.add_recipe_repo("Present-Recipes")
            scene.autopkg_preferences["RECIPE_SEARCH_DIRS"] += [
                os.path.join(root, "com.github.autopkg.never-restored"),
                os.path.join(root, "com.github.someone.not-autopkg"),
            ]
            os.makedirs(os.path.join(root, "com.github.someone.not-autopkg"))
            with scene.isolated():
                mirrored = resolutions.added_recipe_repos()
                original = {name.lower() for name in checks_autopkg.configured_repos(scene.config)}
        self.assertTrue(os.path.basename(present).endswith("Present-Recipes"))
        self.assertEqual(mirrored, original)
        self.assertEqual(mirrored, {"present-recipes"})


class AnUnusedAppIsKeptByOpeningIt(SceneCase):
    """The `unused-apps` re-check asks the usage sources again; the map only knows the past."""

    scenario = SCENARIOS["unused-apps"]

    def test_an_app_still_open_clears_on_its_live_process_before_any_record_moves(self) -> None:
        scene = self.new_scene("running")
        with scene.isolated():
            self.scenario.build(scene)
            scene.running_bundles.update(self.scenario.items(scene))
            code, outcome, output = scene.recheck("unused-apps")
            self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
            self.assertIn("Ancient running, Dusty running", outcome["note"])
            self.assertTrue(scene.light("thirdparty")["passed"], output)

    def test_opening_one_of_two_names_the_other_and_keeps_the_light_failing(self) -> None:
        scene = self.new_scene("one-of-two")
        with scene.isolated():
            self.scenario.build(scene)
            first, last = self.scenario.items(scene)
            scene.open_app(first)
            code, outcome, output = scene.recheck("unused-apps")
            self.assertEqual((code, outcome["outcome"]), (1, OPEN), output)
            self.assertIn("Ancient in-use, Dusty unused", outcome["note"])
            rows = scene.rows("unused-apps")
            self.assertEqual([entry["path"] for row in rows for entry in row["items"]], [last])
            self.assertTrue(rows[0]["title"].startswith("1 app "), rows[0]["title"])
            self.assertFalse(scene.light("thirdparty")["passed"])

    def test_removal_clears_from_the_disk_without_asking_the_usage_sources(self) -> None:
        scene = self.new_scene("removed")
        with scene.isolated():
            self.scenario.build(scene)
            for path in self.scenario.items(scene):
                recheck_scenes.remove(path)
            recheck_scenes.usage_unreadable(scene)
            code, outcome, output = scene.recheck("unused-apps")
            self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)

    def test_light_3_measuring_again_is_believed_over_the_clearance(self) -> None:
        scene = self.new_scene("light-3-again")
        with scene.isolated():
            self.scenario.build(scene)
            self.scenario.remedy(scene)
            code, _, output = scene.recheck("unused-apps")
            self.assertEqual(code, 0, output)
            # Light 3 runs again and rewrites the map: it measured Ancient unused after all.
            scene.recipe_map(
                [recheck_scenes.map_entry(scene, "Ancient", usage="unused", days_idle=200)]
            )
            scene.publish_light_view()
            listed = [entry["name"] for row in scene.rows("unused-apps") for entry in row["items"]]
            self.assertEqual(listed, ["Ancient"])
            with open(scene.report_path) as handle:
                self.assertNotIn(resolutions.CLEARANCES_KEY, json.load(handle))

    def test_the_report_build_never_asks_the_usage_sources(self) -> None:
        # The re-measurement costs an osqueryi spawn or two, and every light publishes the
        # report, so it belongs to the button and never to the build.
        scene = self.new_scene("build")
        with scene.isolated():
            with unittest.mock.patch.object(app_usage, "load_usage", side_effect=AssertionError):
                self.scenario.build(scene)
                scene.publish_light_view()
            self.assertEqual(len(scene.rows("unused-apps")), 1)


class OnePackageTwoLinks(SceneCase):
    """`aws` and `aws_completer`: two links into one package, read by its bill of materials.

    Neither file has build info, a bundle or a `pkgutil --file-info` answer, so the light reads
    both from the receipt sweep. `aws --version` answers and `aws_completer --version` prints
    nothing, which is what the host does; the fake reader answers that way, and records that it
    was asked, because the light never executes a discovered tool to read it.
    """

    PACKAGE = "com.amazon.aws.cli2"
    NAMES = ("aws", "aws_completer")

    def receipt(self, scene: Scene, version: str, installed: float) -> None:
        with open(os.path.join(scene.receipts, self.PACKAGE + ".plist"), "wb") as handle:
            plistlib.dump(
                {
                    "PackageIdentifier": self.PACKAGE,
                    "PackageVersion": version,
                    "InstallPrefixPath": scene.root.lstrip("/"),
                    "InstallDate": datetime.datetime.fromtimestamp(
                        installed, datetime.timezone.utc
                    ).replace(tzinfo=None),
                },
                handle,
            )

    def build(self, scene: Scene, claimed: Tuple[str, ...] = NAMES) -> Dict[str, str]:
        payload = os.path.join(scene.root, "aws-cli")
        os.makedirs(payload)
        # The payload keeps the date it was built, as a pkg leaves it, so only the receipt moves.
        built = time.time() - 30 * 86400
        links = {}
        for name in self.NAMES:
            target = os.path.join(payload, name)
            with open(target, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.utime(target, (built, built))
            links[name] = os.path.join(scene.binaries, name)
            os.symlink(target, links[name])
        scene.package_files[self.PACKAGE] = "aws-cli\n" + "".join(
            "aws-cli/{}\n".format(name) for name in claimed
        )
        self.receipt(scene, "2.43.4", built + 60)
        scene.write_artifact(
            cli_tools.INVENTORY_FILENAME,
            cli_tools.INVENTORY_SCHEMA,
            {
                "tools": [
                    {
                        "name": name,
                        "path": links[name],
                        "version": "2.43.4",
                        "version_source": "pkg-bom",
                        "receipt_package": self.PACKAGE,
                        "signing": "94KV3E626L",
                        "upstream_version": "2.43.7",
                        "currency": cli_tools.CURRENCY_BEHIND,
                        "installable_types": ["install"],
                        "install_recipe": "AWSCLI",
                        "recipe": "AWSCLI",
                        "recipe_note": "",
                    }
                    for name in self.NAMES
                ],
                "search_path": [resolutions.CLI_INSTALL_DIR_DEFAULT, scene.binaries],
            },
        )
        scene.make_override("AWSCLI.install")
        scene.fail("thirdparty", failure("cli_tools_behind", "cli-tools", 2))
        scene.publish_light_view()
        return links

    def recheck_after_install(
        self, scene: Scene, links: Dict[str, str], path: str = ""
    ) -> Tuple[Any, ...]:
        self.receipt(scene, "2.43.7", time.time())
        executed: List[str] = []

        def version_flag(path: str, receipt_reader: Any = None) -> Tuple[str, str, str]:
            del receipt_reader
            executed.append(path)
            answer = "2.43.7" if path == links["aws"] else ""
            return answer, "version-flag" if answer else "", ""

        with unittest.mock.patch.object(cli_tools, "read_version", version_flag):
            code, outcome, output = scene.recheck("cli-tools", path)
        return code, outcome, output, executed

    def test_one_install_clears_both_links(self) -> None:
        scene = self.new_scene("aws")
        with scene.isolated():
            links = self.build(scene)
            (row,) = scene.rows("cli-tools")
            self.assertEqual((row["count"], len(row["items"])), (2, 1), "one command, one item")
            code, outcome, output, executed = self.recheck_after_install(scene, links)
            self.assertEqual(code, 0, output)
            self.assertEqual(scene.rows("cli-tools"), [], output)
            self.assertEqual(executed, [], "a tool the light read without running stays unrun")
            self.assertTrue(scene.light("thirdparty")["passed"], output)
            del outcome

    def test_a_link_nothing_can_read_is_not_verified_rather_than_open(self) -> None:
        # The receipt names `aws` alone: `aws` clears, and nothing measures `aws_completer`, so
        # the honest answer is unknown, with its row kept and its reason named.
        scene = self.new_scene("aws-one-claimed")
        with scene.isolated():
            links = self.build(scene, claimed=("aws",))
            code, outcome, output, executed = self.recheck_after_install(scene, links)
            self.assertEqual(code, 2, output)
            self.assertEqual(outcome["outcome"], UNKNOWN, output)
            self.assertIn("aws_completer", output)
            self.assertEqual(executed, [])
            self.assertEqual(
                [entry["path"] for row in scene.rows("cli-tools") for entry in row["items"]],
                [links["aws"]],
                "nothing published: the report is as the light left it",
            )

    def test_the_item_re_checked_alone_answers_for_every_tool_it_lists(self) -> None:
        # The window sends the item's path, `aws`'s. Re-reading `aws` alone cleared the item on
        # its word while `aws_completer`, listed in the same item, was never looked at.
        scene = self.new_scene("aws-item")
        with scene.isolated():
            links = self.build(scene, claimed=("aws",))
            code, outcome, output, _ = self.recheck_after_install(scene, links, links["aws"])
            self.assertEqual((code, outcome["outcome"]), (2, UNKNOWN), output)
            self.assertEqual(len(scene.rows("cli-tools")), 1, "nothing published")
        scene = self.new_scene("aws-item-both")
        with scene.isolated():
            links = self.build(scene)
            code, outcome, output, _ = self.recheck_after_install(scene, links, links["aws"])
            self.assertEqual((code, outcome["outcome"]), (0, CLEARED), output)
            self.assertEqual(scene.rows("cli-tools"), [], output)


if __name__ == "__main__":
    unittest.main()
