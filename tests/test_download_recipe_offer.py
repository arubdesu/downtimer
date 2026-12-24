"""An app's `.download` recipe as a version source: what may run, and what its check answers.

Every recipe, index and autopkglib directory is a fixture; `run_one_check` is replaced, and the
replacement raises where a recipe must never run, so "not run" is an assertion.
"""

import os
import plistlib
import shutil
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import checks_autopkg
import recipe_feeds
import recipe_index

RECIPE = "com.github.example.download.VirtualBuddy"
PARENT = "com.github.example.download.Base"
NO_RETRY = {"attempts_per_set": 1, "sets": 1, "initial_backoff_seconds": 0}
YAML_DOWNLOAD = """Identifier: com.github.example.download.VirtualBuddy
Input:
  NAME: VirtualBuddy
Process:
- Processor: GitHubReleasesInfoProvider
  Arguments:
    github_repo: insidegui/VirtualBuddy
- Processor: URLDownloader
- Processor: EndOfCheckPhase
"""


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-download-offer-")
        self.addCleanup(shutil.rmtree, self.root)
        library = os.path.join(self.root, "AutoPkg", "autopkglib")
        os.makedirs(library)
        for name in ("GitHubReleasesInfoProvider", "URLDownloader", "EndOfCheckPhase", "__init__"):
            open(os.path.join(library, name + ".py"), "w").close()
        self.autopkg = os.path.join(self.root, "AutoPkg", "autopkg")
        open(self.autopkg, "w").close()
        self.repos = os.path.join(self.root, "RecipeRepos")
        self.checkout = os.path.join(self.repos, "com.github.autopkg.example-recipes")
        os.makedirs(os.path.join(self.checkout, "VirtualBuddy"))
        self.index: Dict[str, Any] = {"identifiers": {}}

    def recipe(
        self,
        identifier: str,
        name: str,
        text: Optional[str] = None,
        plist: Optional[Dict[str, Any]] = None,
    ) -> None:
        relative = os.path.join("VirtualBuddy", name)
        path = os.path.join(self.checkout, relative)
        if plist is not None:
            with open(path, "wb") as handle:
                plistlib.dump(plist, handle)
        else:
            with open(path, "w") as handle:
                handle.write(text or "")
        self.index["identifiers"][identifier] = {
            "repo": "autopkg/example-recipes",
            "path": relative,
        }

    def core(self) -> Any:
        return recipe_index.core_processors(self.autopkg)


class CoreOnly(Fixture):
    def test_autopkgs_own_processors_are_read_from_its_library(self) -> None:
        self.assertEqual(
            self.core(), {"GitHubReleasesInfoProvider", "URLDownloader", "EndOfCheckPhase"}
        )

    def test_a_yaml_recipe_of_core_processors_may_run(self) -> None:
        self.recipe(RECIPE, "VirtualBuddy.download.recipe.yaml", YAML_DOWNLOAD)
        why = recipe_index.core_only_chain(RECIPE, self.index, self.repos, self.core())
        self.assertEqual(why, "")

    def test_a_processor_autopkg_does_not_ship_refuses_the_recipe(self) -> None:
        self.recipe(
            RECIPE,
            "VirtualBuddy.download.recipe.yaml",
            YAML_DOWNLOAD + "- Processor: com.github.someone.shared/Fetcher\n",
        )
        why = recipe_index.core_only_chain(RECIPE, self.index, self.repos, self.core())
        self.assertIn("com.github.someone.shared/Fetcher", why)

    def test_a_parents_foreign_processor_refuses_the_child(self) -> None:
        self.recipe(
            RECIPE,
            "VirtualBuddy.download.recipe",
            plist={
                "Identifier": RECIPE,
                "ParentRecipe": PARENT,
                "Process": [{"Processor": "EndOfCheckPhase"}],
            },
        )
        self.recipe(
            PARENT,
            "Base.download.recipe",
            plist={
                "Identifier": PARENT,
                "Process": [{"Processor": "VendorProcessor"}],
            },
        )
        why = recipe_index.core_only_chain(RECIPE, self.index, self.repos, self.core())
        self.assertIn("VendorProcessor", why)

    def test_an_unlistable_autopkg_refuses_everything(self) -> None:
        self.recipe(RECIPE, "VirtualBuddy.download.recipe.yaml", YAML_DOWNLOAD)
        self.assertTrue(recipe_index.core_only_chain(RECIPE, self.index, self.repos, set()))


class Offer(Fixture):
    ENTRY = {"download_recipe": RECIPE, "bundle_id": "codes.rambo.VirtualBuddy"}

    def offer(self) -> Dict[str, Any]:
        return checks_autopkg.download_recipe_offer(
            self.ENTRY,
            self.autopkg,
            os.path.join(self.root, "cache"),
            self.index,
            self.repos,
            self.core(),
            NO_RETRY,
        )

    def test_a_refused_recipe_is_never_run(self) -> None:
        self.recipe(
            RECIPE, "VirtualBuddy.download.recipe.yaml", YAML_DOWNLOAD + "- Processor: Unshipped\n"
        )
        never = mock.Mock(side_effect=AssertionError("a refused recipe ran"))
        with mock.patch.object(checks_autopkg, "run_one_check", never):
            answer = self.offer()
        self.assertIn("was not run", answer["error"])

    def test_the_version_stated_before_end_of_check_phase_is_the_answer(self) -> None:
        self.recipe(RECIPE, "VirtualBuddy.download.recipe.yaml", YAML_DOWNLOAD)
        asked: List[Tuple[str, List[str], Tuple[str, ...]]] = []

        def ran(target: str, autopkg: str, dirs: List[str], cache: str, inputs: Any) -> Any:
            asked.append((target, dirs, tuple(inputs)))
            return {"summary_results": {}}, None

        figures = checks_autopkg.no_figures("/cache/VirtualBuddy.dmg")
        figures["offered_version"] = "2.2.1"
        figures["offered_source"] = recipe_feeds.OFFER_FROM_RECIPE
        with (
            mock.patch.object(checks_autopkg, "run_one_check", ran),
            mock.patch.object(checks_autopkg, "read_offer", return_value=(figures, "")),
        ):
            answer = self.offer()
        self.assertEqual(
            asked,
            [(RECIPE, [], ("INCLUDE_PRERELEASES=", "latest_only=1"))],
            "the recipe itself, no override dir, asked for GitHub's Latest with prereleases off",
        )
        self.assertEqual((answer.get("version"), answer.get("error")), ("2.2.1", None))

    def test_a_check_that_names_no_version_is_an_error_not_current(self) -> None:
        self.recipe(RECIPE, "VirtualBuddy.download.recipe.yaml", YAML_DOWNLOAD)
        with (
            mock.patch.object(
                checks_autopkg, "run_one_check", return_value=({"summary_results": {}}, None)
            ),
            mock.patch.object(
                checks_autopkg,
                "read_offer",
                return_value=(checks_autopkg.no_figures(""), "no step said"),
            ),
        ):
            answer = self.offer()
        self.assertIn("named no version", answer["error"])


class StableChannel(unittest.TestCase):
    def test_an_input_reaches_autopkg_as_its_own_k_assignment(self) -> None:
        argv_seen: List[List[str]] = []

        def ran(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            argv_seen.append(argv)
            return 0, "", ""

        with (
            mock.patch.object(checks_autopkg.dtcommon, "run", ran),
            mock.patch.object(checks_autopkg, "load_report", return_value=({}, "")),
        ):
            checks_autopkg.run_one_check(
                RECIPE, "/autopkg", [], "/cache", checks_autopkg.STABLE_CHANNEL_INPUTS
            )
        argv = argv_seen[0]
        for assignment in ("INCLUDE_PRERELEASES=", "latest_only=1"):
            position = argv.index(assignment)
            self.assertEqual(argv[position - 1], "-k", assignment + " is its own -k")
