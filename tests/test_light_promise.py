"""The promise the README makes about what a red light means, enforced against the source.

A light goes red for one of two reasons and no others: **here is something to do**, or **I could
not judge**. It must never mean *here is something you cannot do* — a red light that reports a
finding with no remedy trains its reader to ignore it, which costs more than the finding is
worth.

Stated in prose, that decays the moment somebody adds a sixteenth reason. So every reason a check
can fail is discovered from the source by walking the AST, and every one has to be classified
here. Adding a `dtcommon.failure(...)` without saying which kind it is fails this test.

The discovery is every call that *constructs* a reason, rather than every literal appended to a
list named `failures`. That earlier rule missed the reasons built inside a `return [...]` — a
feed that could not be read, a scan that would not run — which is exactly the fail-closed half
this promise is about. Dependency failures are included for the same reason: they reach a light
like any other reason now, and being fail-closed by construction is a classification, not an
exemption from being listed.
"""

import ast
import os
import unittest
from typing import Any, Dict, List, Optional, Tuple

DAEMON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")
CHECK_MODULES = (
    "checks_apple.py",
    "checks_git.py",
    "checks_autopkg.py",
    "dependencies.py",
    "jetbrains_toolbox.py",
)
# Lists whose contents become a light's failure summary. `parts` is light 2's, which merges repo
# offenders with pin failures before handing the result to make_light.
FAILURE_LISTS = ("failures", "parts")

REMEDIABLE = "remediable"
FAIL_CLOSED = "fail-closed"
OPT_IN = "opt-in"

# Every reason a light can report red, and which of the two permitted meanings it has.
# OPT_IN entries cannot fire unless an operator sets a preference, so the default build keeps the
# promise whatever they are classified as; they are listed to keep the inventory complete.
CLASSIFIED: Dict[str, Tuple[str, str]] = {
    # ── light 1
    "macos_behind": (REMEDIABLE, "softwareupdate installs it"),
    "unpatched_cves": (REMEDIABLE, "the same OS update closes them"),
    "signal_delivery_stalled": (
        REMEDIABLE,
        "background config-data delivery looks stuck, which a setting or profile explains",
    ),
    "signal_unreadable": (FAIL_CLOSED, "the local version could not be read, so no verdict"),
    "store_apps_outdated": (
        REMEDIABLE,
        "the App Store updates them; an update it may not offer yet is held and not counted",
    ),
    "store_apps_unresolved": (
        OPT_IN,
        "Apple lists no version for them; fails only under MacAppStoreUnresolvedFails",
    ),
    "sofa_unreachable": (FAIL_CLOSED, "the feed could not be read, so nothing was compared"),
    "xprotect_unavailable": (FAIL_CLOSED, "no feed, so no comparison was made"),
    "beta_feed_disabled": (FAIL_CLOSED, "no release data and the beta fallback is off"),
    "beta_feed_unavailable": (FAIL_CLOSED, "the beta feed could not be read"),
    "no_feed_knows_this_build": (FAIL_CLOSED, "neither feed lists this build, so no verdict"),
    "beta_build_behind": (REMEDIABLE, "a newer beta is published"),
    "beta_build_uncomparable": (FAIL_CLOSED, "a build string that will not order, so no verdict"),
    "softwareupdate_unavailable": (FAIL_CLOSED, "the scan could not run, so nothing was seen"),
    "apple_updates_offered": (REMEDIABLE, "Software Update installs them; the row opens it"),
    "store_lookup_unavailable": (FAIL_CLOSED, "Apple's API could not be asked"),
    # ── light 2
    "repos_need_attention": (REMEDIABLE, "each offender has a git command"),
    "git_root_missing": (
        FAIL_CLOSED,
        "a configured root could not be walked, so nothing in it was judged",
    ),
    # ── light 3
    "cli_tools_behind": (REMEDIABLE, "per-tool make-override then a run"),
    "apps_unused": (REMEDIABLE, "each one is opened to keep it, or removed by hand"),
    "apps_not_ready": (REMEDIABLE, "make-override, or repo-add"),
    "apps_unrecipeable": (
        OPT_IN,
        "recipe authoring or upstream work; fails only under AutopkgUnrecipeableAppsFail",
    ),
    "nothing_verified": (
        FAIL_CLOSED,
        "nothing was checked, so there is no verdict to report",
    ),
    "updates_available": (REMEDIABLE, "run the recipe"),
    "awaiting_baseline": (FAIL_CLOSED, "a first check has no baseline to compare against"),
    "check_errors": (
        REMEDIABLE,
        "the row names each failed recipe and the verbose run that reproduces it; fixing the "
        "override, the recipe or its repo closes it. GitHub's rate limit never lands here",
    ),
    "provenance_unavailable": (FAIL_CLOSED, "counts cannot be trusted without it"),
    "toolbox_tools_behind": (REMEDIABLE, "Toolbox updates them; the row opens it"),
    "packages_behind": (REMEDIABLE, "per-package autopkg run, or make-override then a run"),
    "managed_packages_behind": (
        REMEDIABLE,
        "a formula the user manages, by Mine or a Brewfile, is behind; its row hands over brew "
        "upgrade. A team's newer version never lands here",
    ),
    "apps_behind_own_updater": (REMEDIABLE, "Open App; the app's own updater installs it"),
    "recipe_feed_stale": (
        REMEDIABLE,
        "point the override at the app's own feed and run it, or the app's own updater",
    ),
    "staged_update_older": (
        REMEDIABLE,
        "remove the staged update; the row hands over the rm -rf of its directory",
    ),
    "app_leftover_running": (
        REMEDIABLE,
        "boot the job out and remove its plist and helper; the row hands over each command",
    ),
    "rosetta_fixable": (
        REMEDIABLE,
        "set the override's architecture input, or make-override the arm64 recipe, then run it",
    ),
    "rosetta_forced": (REMEDIABLE, "untick Open using Rosetta in the app's Get Info window"),
    # ── any light
    "dependency_unusable": (FAIL_CLOSED, "a check that cannot run is fail-closed"),
    "dependency_missing": (
        FAIL_CLOSED,
        "full mode only: a missing tool fails the light that needs it; degraded mode drops the "
        "reason and reports what was not checked in the light's coverage instead",
    ),
}


def failure_reasons() -> Dict[str, List[str]]:
    """Every reason key a check module can construct, per module, found by walking the AST.

    Source inspection rather than a runtime sweep because provoking all thirty would mean
    fabricating thirty machine states, and a reason nobody can provoke is exactly the one that
    would slip through.
    """
    found: Dict[str, List[str]] = {}
    for name in CHECK_MODULES:
        with open(os.path.join(DAEMON, name)) as handle:
            tree = ast.parse(handle.read())
        for node in ast.walk(tree):
            reason = constructed_reason(node)
            if reason is not None:
                found.setdefault(name, []).append(reason)
    return found


def constructed_reason(node: ast.AST) -> Optional[str]:
    """The reason key this node builds, or None if it does not build one.

    `dtcommon.failure(reason, text, ...)` or `text_keys.failure(reason, ...)` wherever it
    appears — appended, inserted, or returned inside a list. The key rather than the wording:
    the key is the stable half, so rewording a summary cannot silently orphan a classification.
    """
    if not isinstance(node, ast.Call):
        return None
    function = node.func
    if not isinstance(function, ast.Attribute) or function.attr != "failure":
        return None
    owner = function.value
    if not isinstance(owner, ast.Name) or owner.id not in ("dtcommon", "text_keys"):
        return None
    if not node.args or not isinstance(node.args[0], ast.Constant):
        return None
    return str(node.args[0].value)


class RedMeansSomethingToDoOrCannotJudge(unittest.TestCase):
    def test_every_failure_reason_in_the_source_is_classified(self) -> None:
        discovered = {item for items in failure_reasons().values() for item in items}
        unclassified = sorted(discovered - set(CLASSIFIED))
        self.assertEqual(
            unclassified,
            [],
            "a light can now fail for a reason nobody has classified. Add it to CLASSIFIED as "
            "remediable (the finding has a way to close it), fail-closed (no verdict was "
            "reached), or opt-in (it cannot fire unless a preference is set).",
        )

    def test_no_classification_outlives_the_reason_it_described(self) -> None:
        discovered = {item for items in failure_reasons().values() for item in items}
        stale = sorted(set(CLASSIFIED) - discovered)
        self.assertEqual(stale, [], "CLASSIFIED describes reasons the source no longer has")

    def test_nothing_unactionable_reddens_a_light_by_default(self) -> None:
        """The promise itself. A default build may only go red for the two permitted meanings."""
        for template, (kind, why) in sorted(CLASSIFIED.items()):
            self.assertIn(kind, (REMEDIABLE, FAIL_CLOSED, OPT_IN), template)
            self.assertTrue(why, "every classification states its reasoning: " + template)
        by_default = {template for template, (kind, _) in CLASSIFIED.items() if kind != OPT_IN}
        unactionable = {
            template
            for template in by_default
            if CLASSIFIED[template][0] not in (REMEDIABLE, FAIL_CLOSED)
        }
        self.assertEqual(unactionable, set())

    def test_the_opt_in_reasons_really_are_behind_a_preference(self) -> None:
        """An OPT_IN classification is a claim about the source, so check the source makes it."""
        guards = {
            "store_apps_unresolved": ("checks_apple.py", "mac_app_store_unresolved_fails"),
            "apps_unrecipeable": ("checks_autopkg.py", "unrecipeable_apps_fail"),
        }
        for reason, (module, preference) in guards.items():
            self.assertEqual(CLASSIFIED[reason][0], OPT_IN, reason)
            with open(os.path.join(DAEMON, module)) as handle:
                source = handle.read()
            self.assertIn(preference, source, "{} is not gated in {}".format(reason, module))

    def test_a_reason_a_row_could_close_says_which_category_closes_it(self) -> None:
        """The join between the two surfaces, checked rather than assumed.

        A light says why it is failing; the window says what closes it. `reason` alone cannot
        connect them, so a reason a *row* could clear has the category that clears it — and
        `reconcile_light_verdict` uses exactly that to turn a square green without a full run.

        The exceptions are named individually rather than waved at: these are remediable by
        somebody installing an OS update, which produces no row here. `apple_updates_offered`
        left this list when it gained the `apple-updates` row: it failed light 1 on 2026-10-27
        with nothing in the window, and these four can do the same.
        """
        closed_elsewhere = {
            "macos_behind",
            "unpatched_cves",
            "beta_build_behind",
            # Closed by turning automatic config-data installation back on, or by removing the
            # profile suppressing it. A setting rather than a row, so there is no category -
            # and the light only reports this once the lag is too old to be ordinary delivery.
            "signal_delivery_stalled",
        }
        for name in CHECK_MODULES:
            with open(os.path.join(DAEMON, name)) as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                reason = constructed_reason(node)
                if reason is None or CLASSIFIED.get(reason, ("", ""))[0] != REMEDIABLE:
                    continue
                if reason in closed_elsewhere:
                    continue
                assert isinstance(node, ast.Call)
                categories = [word.arg for word in node.keywords]
                self.assertIn(
                    "category",
                    categories,
                    "{} is remediable in the window but names no category, so closing the "
                    "finding cannot clear the light".format(reason),
                )


def disagreements(lights: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> List[str]:
    """Every way `status.json` and `resolutions.json` contradict each other, as sentences.

    Three, all of which a reader sees:

    - a passing light owning a blocking row - the square passing beside a row failing it;
    - a failing light's reason naming categories none of which has a blocking row - a red
      square the window offers nothing for, and a re-check can never close it either, since
      it closes reasons on blocking rows. Blocking rows count whichever light files them, as
      `reconcile_light_verdict` counts them: `dependencies` rows sit under apple and back
      reasons on all three lights. A reason naming no category is exempt - nothing in the
      window closes it, and the menu says so beside it;
    - a failing light from before structured reasons whose rows are all optional.
    """
    blocking_categories = {str(row["category"]) for row in rows if row["blocks_light"]}
    owned: Dict[str, List[bool]] = {}
    for row in rows:
        owned.setdefault(str(row["light"]), []).append(bool(row["blocks_light"]))
    problems: List[str] = []
    for light in lights:
        key = str(light["key"])
        flags = owned.get(key, [])
        if light["passed"]:
            if any(flags):
                problems.append("{} passes but owns a blocking row".format(key))
            continue
        reasons = light.get("failures") or []
        if not reasons and flags and not any(flags):
            problems.append("{} fails but every row is optional".format(key))
        for reason in reasons:
            named = [part for part in str(reason.get("category", "")).split(",") if part]
            if named and not any(part in blocking_categories for part in named):
                problems.append(
                    "{} fails for {} but nothing in {} blocks".format(
                        key, reason["reason"], reason["category"]
                    )
                )
    return problems


def failing(key: str, reason: str, category: str) -> Dict[str, Any]:
    """A failing light with one structured reason."""
    return {
        "key": key,
        "passed": False,
        "failures": [{"reason": reason, "category": category, "text": reason, "count": 1}],
    }


def row(light: str, category: str, blocks: bool) -> Dict[str, Any]:
    return {"light": light, "category": category, "blocks_light": blocks}


class PublishedArtifactsAgree(unittest.TestCase):
    """The cross-artifact form of the promise, which `disagreements` states.

    The AST test above checks what the *source* can fail for. This checks the two published
    documents do not contradict each other, which is what a reader actually sees — a passing
    light beside a row marked as failing it is a straight lie, and it happened: the
    superseded Apple apps row inherited a category-wide flag while light 1 was passing.

    These pin the function on hand-built documents. What makes it an invariant rather than a
    definition is `test_git_light_rows`, which applies it to documents the daemon itself wrote -
    and the reason that is a separate test is the reason this one missed a real failure: light 2
    failed for six dirty forks with no blocking row anywhere in the window, and nothing here ever
    read a document the daemon had produced.
    """

    def test_a_passing_light_owning_a_blocking_row_is_flagged(self):
        lights = [{"key": "apple", "passed": True}]
        rows = [row("apple", "mac-app-store", True)]
        self.assertEqual(disagreements(lights, rows), ["apple passes but owns a blocking row"])

    def test_the_shape_the_daemon_now_publishes_is_consistent(self):
        lights = [
            {"key": "apple", "passed": True, "failures": []},
            failing("git", "repos_need_attention", "git-repos,duplicate-recipe-repos"),
            failing("thirdparty", "apps_not_ready", "autopkg-overrides,autopkg-repos"),
        ]
        rows = [
            row("apple", "apple-bundled", False),
            row("git", "duplicate-recipe-repos", True),
            row("git", "git-repos", False),
            row("thirdparty", "autopkg-repos", True),
            row("thirdparty", "autopkg-recipes", False),
        ]
        self.assertEqual(disagreements(lights, rows), [])

    def test_a_legacy_failing_light_whose_rows_are_all_optional_is_flagged(self):
        # Either the light should pass or a row is mislabeled; both are worth knowing.
        lights = [{"key": "git", "passed": False}]
        rows = [row("git", "git-repos", False)]
        self.assertEqual(disagreements(lights, rows), ["git fails but every row is optional"])

    def test_the_shape_published_on_2026_10_22_is_flagged(self):
        # Measured from the operator's documents: one reason naming git-repos, the six forks
        # filed non-blocking under duplicate-recipe-repos, git-repos with one optional row.
        lights = [failing("git", "repos_need_attention", "git-repos")]
        rows = [row("git", "duplicate-recipe-repos", False), row("git", "git-repos", False)]
        self.assertEqual(
            disagreements(lights, rows),
            ["git fails for repos_need_attention but nothing in git-repos blocks"],
        )

    def test_the_shape_published_on_2026_12_07_is_flagged(self):
        # Both categories named, and the only row the safely-reproducible duplicates, which
        # never blocks: two development clones on pushed topic branches failed the light.
        lights = [failing("git", "repos_need_attention", "git-repos,duplicate-recipe-repos")]
        rows = [row("git", "duplicate-recipe-repos", False)]
        self.assertEqual(
            disagreements(lights, rows),
            [
                "git fails for repos_need_attention but nothing in "
                "git-repos,duplicate-recipe-repos blocks"
            ],
        )

    def test_another_categorys_blocking_row_does_not_back_a_reason(self):
        # What a per-light check cannot see: the light owns a blocking row, so "every row is
        # optional" is false, and the reason that row does not belong to is still unbacked.
        lights = [
            {
                "key": "thirdparty",
                "passed": False,
                "failures": [
                    failing("thirdparty", "apps_not_ready", "autopkg-overrides")["failures"][0],
                    failing("thirdparty", "packages_behind", "pkg-receipts")["failures"][0],
                ],
            }
        ]
        rows = [
            row("thirdparty", "pkg-receipts", True),
            row("thirdparty", "autopkg-overrides", False),
        ]
        self.assertEqual(
            disagreements(lights, rows),
            ["thirdparty fails for apps_not_ready but nothing in autopkg-overrides blocks"],
        )

    def test_a_blocking_row_under_another_light_backs_the_reason(self):
        # `dependencies` rows are filed under apple and back the reason git fails for.
        lights = [
            {
                "key": "apple",
                "passed": False,
                "failures": [
                    failing("apple", "dependency_unusable", "dependencies")["failures"][0],
                ],
            },
            failing("git", "dependency_unusable", "dependencies"),
        ]
        rows = [row("apple", "dependencies", True)]
        self.assertEqual(disagreements(lights, rows), [])

    def test_a_reason_naming_no_category_is_not_owed_a_row(self):
        lights = [failing("git", "git_root_missing", "")]
        self.assertEqual(disagreements(lights, [row("git", "git-repos", False)]), [])


if __name__ == "__main__":
    unittest.main()
