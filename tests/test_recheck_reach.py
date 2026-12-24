"""What a re-check can see: a repo measured into another class, and a scratch support directory.

Two gaps a re-check had, each pinned here end to end:

- A repo pushed since light 2 ran stayed in "commits that exist nowhere else", answered *still
  open* under that row's title, because narrowing removed repos from rows and never moved one.
  It is now filed by its fresh record, in the re-check's answer, in what it publishes, and in
  every republish until git-repos.json is rewritten.
- `--status` moved status.json and left `recipe_map_path` at the configured support directory,
  so a scratch run rewrote the live recipe map and a scratch re-check read it.
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List

import downtimer
import dtcommon
import dtconfig
import resolutions
from recheck_scenes import Scene, failure

UNPUSHED_TITLE = "commits that exist nowhere else"
OFF_DEFAULT_TITLE = "checked out somewhere other than the remote's default"


class ARepoPushedSinceTheLightRanIsFiledWhereItNowBelongs(unittest.TestCase):
    """alpha has a commit only on this disk and beta is a pushed topic branch; alpha is pushed."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-refile-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.scene = Scene(self.root)
        isolated = self.scene.isolated()
        isolated.__enter__()
        self.addCleanup(isolated.__exit__, None, None, None)
        self.alpha = self.scene.repository("alpha")
        self.beta = self.scene.repository("beta")
        with open(os.path.join(self.alpha, "MORE"), "w") as handle:
            handle.write("more\n")
        self.scene.git(self.alpha, "add", "MORE")
        self.scene.git(self.alpha, "commit", "--quiet", "-m", "only here")
        self.scene.inspect_into_records([self.alpha, self.beta], {})
        self.scene.fail("git", failure("repos_need_attention", "git-repos", 2))
        self.scene.publish_light_view()

    def filed(self) -> Dict[str, List[str]]:
        """Each git-repos row's title, mapped to the repo names it lists."""
        return {
            str(row["title"]): sorted(os.path.basename(entry["path"]) for entry in row["items"])
            for row in self.scene.rows("git-repos")
        }

    def title_holding(self, phrase: str) -> str:
        return next(title for title in self.filed() if phrase in title)

    def test_the_light_files_alpha_as_unpushed(self) -> None:
        # The control: without it, the cases below could pass on a scene that never had the row.
        self.assertEqual(self.filed()[self.title_holding(UNPUSHED_TITLE)], ["alpha"])
        self.assertEqual(self.filed()[self.title_holding(OFF_DEFAULT_TITLE)], ["beta"])

    def test_a_category_recheck_moves_alpha_into_the_off_default_row(self) -> None:
        self.scene.git(self.alpha, "push", "--quiet")
        code, document, _ = self.scene.recheck("git-repos")
        self.assertEqual(code, 1, document["note"])
        self.assertNotIn(UNPUSHED_TITLE, document["note"])
        self.assertEqual(
            self.filed(), {"2 repos " + OFF_DEFAULT_TITLE: ["alpha", "beta"]}, document["note"]
        )

    def test_one_item_recheck_answers_with_the_row_it_now_sits_in(self) -> None:
        self.scene.git(self.alpha, "push", "--quiet")
        code, document, _ = self.scene.recheck("git-repos", self.alpha)
        self.assertEqual(code, 1, document["note"])
        self.assertIn("still open: 1 repo " + OFF_DEFAULT_TITLE, document["note"])
        # Published around the one repo: beta was not measured, and is filed beside it as before.
        self.assertEqual(self.filed(), {"2 repos " + OFF_DEFAULT_TITLE: ["alpha", "beta"]})

    def test_a_republish_files_alpha_where_the_recheck_did_until_the_light_runs(self) -> None:
        self.scene.git(self.alpha, "push", "--quiet")
        self.scene.recheck("git-repos", self.alpha)
        # Another light finishing republishes from git-repos.json, which still says unpushed.
        self.scene.publish_light_view()
        self.assertEqual(self.filed(), {"2 repos " + OFF_DEFAULT_TITLE: ["alpha", "beta"]})
        # Light 2 measuring again replaces the record, and with it the re-check's.
        self.scene.inspect_into_records([self.alpha, self.beta], {})
        self.scene.publish_light_view()
        self.assertEqual(self.filed(), {"2 repos " + OFF_DEFAULT_TITLE: ["alpha", "beta"]})
        payload = json.load(open(self.scene.report_path))
        self.assertFalse(
            [
                entry
                for entry in payload.get(resolutions.CLEARANCES_KEY, [])
                if resolutions.REFILED_KEY in entry
            ],
            "a refiling outlived the record it was measured against",
        )

    def test_a_repo_that_did_not_move_class_keeps_its_row(self) -> None:
        # Not pushed: alpha is measured again and is still unpushed, so nothing is refiled.
        code, document, _ = self.scene.recheck("git-repos", self.alpha)
        self.assertEqual(code, 1, document["note"])
        self.assertIn(UNPUSHED_TITLE, document["note"])
        self.assertEqual(self.filed()[self.title_holding(UNPUSHED_TITLE)], ["alpha"])


class ARefilingIsRecordedAgainstOneRecord(unittest.TestCase):
    """The clearance record keeps a refiled repo exactly as long as the paths it clears."""

    def previous(self, basis: List[int]) -> List[Dict[str, Any]]:
        return [
            {
                "category": "git-repos",
                "basis": basis,
                "paths": [],
                resolutions.REFILED_KEY: {"/src/alpha": {"remediation_class": "x"}},
            }
        ]

    def test_a_refiling_is_carried_while_the_record_is_the_same(self) -> None:
        records = resolutions.recorded_clearances(
            self.previous([1, 2, 3]), "git-repos", set(), {"/src/beta"}, [1, 2, 3]
        )
        self.assertEqual(list(records[0][resolutions.REFILED_KEY]), ["/src/alpha"])

    def test_a_refiling_made_against_an_earlier_record_is_dropped(self) -> None:
        records = resolutions.recorded_clearances(
            self.previous([1, 2, 3]), "git-repos", set(), {"/src/beta"}, [4, 5, 6]
        )
        self.assertEqual(records, [])

    def test_a_repo_listed_again_without_moving_leaves_it(self) -> None:
        records = resolutions.recorded_clearances(
            self.previous([1, 2, 3]), "git-repos", set(), {"/src/alpha"}, [1, 2, 3]
        )
        self.assertEqual(records, [])


class ScratchStatusTakesTheRecipeMapWithIt(unittest.TestCase):
    """`--status` names a scratch support directory; the recipe map beside the live one moves."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-relocate-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.live = os.path.join(self.root, "live")
        self.scratch = os.path.join(self.root, "scratch")

    def config(self, map_path: str) -> Dict[str, Any]:
        return {
            "status_path": os.path.join(self.live, "status.json"),
            "autopkg": {"recipe_map_path": map_path},
        }

    def test_a_map_beside_the_configured_status_moves_to_the_scratch_directory(self) -> None:
        config = self.config(os.path.join(self.live, "autopkg-recipe-map.json"))
        dtconfig.relocate_status(config, os.path.join(self.scratch, "status.json"))
        self.assertEqual(config["status_path"], os.path.join(self.scratch, "status.json"))
        self.assertEqual(
            config["autopkg"]["recipe_map_path"],
            os.path.join(self.scratch, "autopkg-recipe-map.json"),
        )

    def test_a_map_the_operator_placed_elsewhere_stays(self) -> None:
        elsewhere = os.path.join(self.root, "maps", "autopkg-recipe-map.json")
        config = self.config(elsewhere)
        dtconfig.relocate_status(config, os.path.join(self.scratch, "status.json"))
        self.assertEqual(config["autopkg"]["recipe_map_path"], elsewhere)

    def test_the_configured_status_moves_nothing(self) -> None:
        beside = os.path.join(self.live, "autopkg-recipe-map.json")
        config = self.config(beside)
        dtconfig.relocate_status(config, os.path.join(self.live, "status.json"))
        self.assertEqual(config["autopkg"]["recipe_map_path"], beside)

    def test_a_scratch_recheck_reads_the_scratch_map(self) -> None:
        seen: Dict[str, str] = {}

        def report(config: Dict[str, Any], status_path: str) -> Dict[str, Any]:
            seen["map"] = config["autopkg"]["recipe_map_path"]
            return {"resolutions": []}

        config = self.config(os.path.join(self.live, "autopkg-recipe-map.json"))
        with (
            unittest.mock.patch.object(dtconfig, "load_config", lambda path: (config, None)),
            unittest.mock.patch.object(resolutions, "build_report", report),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            resolutions.main(["--json", "--status", os.path.join(self.scratch, "status.json")])
        self.assertEqual(seen["map"], os.path.join(self.scratch, "autopkg-recipe-map.json"))

    def test_a_scratch_light_run_writes_the_scratch_map(self) -> None:
        relocated: Dict[str, Any] = {}

        class Stop(Exception):
            """Ends `main` once the config is relocated, before any light runs."""

        def stop_after(config: Dict[str, Any], arguments: Any) -> Any:
            relocated.update(config)
            raise Stop()

        config = self.config(os.path.join(self.live, "autopkg-recipe-map.json"))
        with (
            unittest.mock.patch.object(dtconfig, "load_config", lambda path: (config, None)),
            unittest.mock.patch.object(
                downtimer.dependencies,
                "running_interpreter_is_approved",
                lambda config: (True, "fixture"),
            ),
            unittest.mock.patch.object(downtimer, "resolve_splay", stop_after),
            # `main` opens the operator's own log first; host_guard refuses that write.
            unittest.mock.patch.object(dtcommon, "open_log_file", return_value=None),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(Stop):
                downtimer.main(
                    ["downtimer.py", "--status", os.path.join(self.scratch, "status.json")]
                )
        self.assertEqual(
            relocated["autopkg"]["recipe_map_path"],
            os.path.join(self.scratch, "autopkg-recipe-map.json"),
        )


if __name__ == "__main__":
    unittest.main()
