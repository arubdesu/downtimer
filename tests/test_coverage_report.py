"""Generating coverage-gaps.md's measured sections instead of transcribing them.

The document's numbers move without anybody editing it, so what these tests pin is not the
arithmetic but the properties that make a generated block trustworthy: the in-scope denominator
excludes exactly the four provenance states and nothing else, a state the classifier grows later
cannot be silently dropped, a missing input fails before half a block is printed, and stdout
contains only markdown so a paste cannot pick up a progress line.
"""

import contextlib
import io
import json
import os
import re
import tempfile
import unittest
from typing import Any, Dict, List, Tuple

import artifacts
import coverage_report
import recipe_index

RECIPE_MAP: Dict[str, Any] = {
    "schema": 2,
    "generated_utc": "2026-09-03T01:19:17Z",
    "entries": [
        {"app": "Apparency", "state": "needs_override"},
        {"app": "kitty", "state": "needs_override"},
        {"app": "Zed", "state": "no_install_recipe"},
        {"app": "Falcon", "state": "no_recipe"},
        {"app": "Keynote", "state": "mac_app_store"},
        {"app": "Chrome", "state": "munki_managed"},
        {"app": "FyxTool", "state": "in_house"},
        {"app": "Safari", "state": "apple_bundled"},
    ],
}
GIT_RECORDS: Dict[str, Any] = {
    "schema": 1,
    "generated_utc": "2026-09-03T01:19:16Z",
    "repos": [
        {"name": "MDM", "path": "~/Documents/GitHub/MDM", "remediation_class": "dirty_tree"},
        {"name": "santa", "path": "~/Documents/GitHub/santa", "remediation_class": "clean"},
        {
            "name": "example-service",
            "path": "~/Documents/work_repos/example-service",
            "remediation_class": "unpushed_commits",
        },
        {
            "name": "com.github.autopkg.homebysix-recipes",
            "path": "~/Library/AutoPkg/RecipeRepos/com.github.autopkg.homebysix-recipes",
            "remediation_class": "clean",
            "is_recipe_repo": True,
        },
    ],
}
SEARCH_INDEX: Dict[str, Any] = {
    "shortnames": {
        "Apparency.download": ["com.github.kevinmcox.download.Apparency"],
        "Apparency.install": ["com.github.kevinmcox.install.Apparency"],
        "Suspicious Package.install": ["com.github.kevinmcox.install.SuspiciousPackage"],
        "GitHubCLI.pkg": ["com.github.homebysix.pkg.GitHubCLI"],
    },
    "identifiers": {
        "com.github.kevinmcox.download.Apparency": {"repo": "autopkg/kevinmcox-recipes"},
        "com.github.kevinmcox.install.Apparency": {"repo": "autopkg/kevinmcox-recipes"},
        "com.github.kevinmcox.install.SuspiciousPackage": {"repo": "autopkg/kevinmcox-recipes"},
        "com.github.homebysix.pkg.GitHubCLI": {"repo": "autopkg/homebysix-recipes"},
    },
}
SENTINEL: Dict[str, Any] = {
    "schema": 1,
    "fetched_utc": "2026-09-03T01:16:48Z",
    "source": "https://raw.githubusercontent.com/autopkg/index/main/v1/index.json",
    "identifier_count": 4,
    "shortname_count": 4,
}


RESOLUTIONS: Dict[str, Any] = {
    "generated_utc": "2026-09-03T00:00:00Z",
    "resolutions": [
        {
            "category": "git-repos",
            "title": "1 repo needs a push",
            "tier": 3,
            "light": "git",
            "count": 1,
            "command": "git push",
        },
    ],
}


def write_support_dir(directory: str, **documents: Dict[str, Any]) -> None:
    """Lay down whichever support-directory files a test needs, and only those."""
    filenames = {
        "resolutions": coverage_report.RESOLUTIONS_FILENAME,
        "recipe_map": coverage_report.RECIPE_MAP_FILENAME,
        "git_records": coverage_report.GIT_RECORDS_FILENAME,
        "search_index": coverage_report.SEARCH_INDEX_FILENAME,
    }
    for label, payload in documents.items():
        target = os.path.join(directory, filenames[label])
        with open(target, "w") as handle:
            json.dump(payload, handle)
        if label == "search_index":
            # Naming the index it describes, as `recipe_index.write_sentinel` does.
            sentinel = dict(SENTINEL, index_identity=artifacts.file_identity(target))
            with open(recipe_index.sentinel_path(target), "w") as sentinel_handle:
                json.dump(sentinel, sentinel_handle)


def run_main(argv: List[str]) -> Tuple[int, str, str]:
    """(exit code, stdout, stderr). Both streams captured, because which stream a line lands on
    is the contract: stdout is pasted into the document, stderr is not."""
    out_stream, err_stream = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out_stream), contextlib.redirect_stderr(err_stream):
        code = coverage_report.main(argv)
    return code, out_stream.getvalue(), err_stream.getvalue()


def paragraph_containing(markdown: str, needle: str) -> str:
    for line in markdown.splitlines():
        if needle in line:
            return line
    return ""


class AppStateTests(unittest.TestCase):
    def test_in_scope_denominator_excludes_only_provenance_states(self) -> None:
        block = coverage_report.render_apps(RECIPE_MAP)
        summary = paragraph_containing(block, "installed. ")
        # 8 apps, 4 of them covered by somebody else, so 4 are autopkg's problem at all.
        self.assertIn("8 apps installed", summary)
        self.assertIn("4 are patched by somebody other than autopkg", summary)
        self.assertIn("so 4 are in scope", summary)
        self.assertIn("0 ready, 2 closable with one command, 2 needing recipe", summary)

    def test_summary_paragraph_is_one_line(self) -> None:
        """Hard-wrapped markdown is a standing objection; the emitted prose must be one line."""
        summary = paragraph_containing(coverage_report.render_apps(RECIPE_MAP), "in scope")
        self.assertTrue(summary.endswith("upstream work."), summary)

    def test_every_state_prints_including_the_empty_ones(self) -> None:
        block = coverage_report.render_apps(RECIPE_MAP)
        for state, _, _ in coverage_report.APP_STATES:
            self.assertIn("| `{}` |".format(state), block)
        # A zero is a result: needs_repo empty means nothing is waiting on a repo-add.
        self.assertIn("| `needs_repo` | 0 |", block)
        self.assertIn("| `needs_override` | 2 |", block)

    def test_unrecognized_state_is_flagged_and_counted_in_scope(self) -> None:
        grown: Dict[str, Any] = dict(RECIPE_MAP)
        grown["entries"] = list(RECIPE_MAP["entries"]) + [{"app": "New", "state": "needs_signing"}]
        block = coverage_report.render_apps(grown)
        self.assertIn("`needs_signing`", block)
        self.assertIn("unrecognized state", block)
        summary = paragraph_containing(block, "installed. ")
        self.assertIn("9 apps installed", summary)
        # Still 4 covered elsewhere, so the unknown state has to land in the denominator.
        self.assertIn("so 5 are in scope", summary)

    def test_missing_state_key_does_not_vanish(self) -> None:
        block = coverage_report.render_apps({"entries": [{"app": "Nameless"}]})
        self.assertIn("`unclassified`", block)
        self.assertIn("1 app installed", block)


class GitRecordTests(unittest.TestCase):
    def test_offenders_are_the_non_clean_repos(self) -> None:
        block = coverage_report.render_git(GIT_RECORDS)
        summary = paragraph_containing(block, "inspected across")
        self.assertIn("4 repos inspected", summary)
        self.assertIn("2 clean and 2 needing attention", summary)
        self.assertIn("1 are AutoPkg recipe-repo checkouts", summary)

    def test_parents_are_grouped_and_home_is_contracted(self) -> None:
        home = os.path.expanduser("~")
        records = {
            "generated_utc": "now",
            "repos": [
                {"path": os.path.join(home, "Documents/GitHub/one"), "remediation_class": "clean"},
                {"path": os.path.join(home, "Documents/GitHub/two"), "remediation_class": "clean"},
            ],
        }
        block = coverage_report.render_git(records)
        self.assertIn("| `~/Documents/GitHub` | 2 |", block)
        self.assertNotIn(home, block)

    def test_class_order_is_risk_order_not_count_order(self) -> None:
        block = coverage_report.render_git(GIT_RECORDS)
        positions = [block.index("`{}`".format(name)) for name in coverage_report.GIT_CLASS_ORDER]
        self.assertEqual(positions, sorted(positions))


class SearchIndexTests(unittest.TestCase):
    def test_shortname_keys_collapse_to_normalized_bases(self) -> None:
        block = coverage_report.render_index(SEARCH_INDEX, SENTINEL, GIT_RECORDS)
        self.assertIn("| shortname keys (`Base.type`) | 4 |", block)
        # Apparency.download and Apparency.install share a base; "Suspicious Package" normalizes.
        self.assertIn("| normalized shortname bases | 3 |", block)
        self.assertIn("| distinct recipe types | 3 |", block)

    def test_repo_counts_separate_the_org_from_this_mac(self) -> None:
        block = coverage_report.render_index(SEARCH_INDEX, SENTINEL, GIT_RECORDS)
        self.assertIn("| repos publishing recipes | 2 |", block)
        self.assertIn("| ... of those, named `*-recipes` | 2 |", block)
        self.assertIn("| recipe repos checked out on this Mac | 1 |", block)

    def test_counts_come_from_the_document_not_the_sentinel(self) -> None:
        """The sentinel records counts at fetch time; a replaced file would report the old size."""
        lying: Dict[str, Any] = dict(SENTINEL)
        lying["identifier_count"] = 99999
        block = coverage_report.render_index(SEARCH_INDEX, lying, GIT_RECORDS)
        self.assertIn("| recipe identifiers | 4 |", block)
        self.assertNotIn("99,999", block)

    def test_shortname_without_a_type_is_reported_rather_than_dropped(self) -> None:
        malformed = {"shortnames": {"Bare": ["x"]}, "identifiers": {}}
        block = coverage_report.render_index(malformed, SENTINEL, GIT_RECORDS)
        self.assertIn("| shortname keys with no type | 1 |", block)


class EntrypointTests(unittest.TestCase):
    def test_all_sections_render_with_their_commands(self) -> None:
        with tempfile.TemporaryDirectory() as support:
            write_support_dir(
                support,
                resolutions=RESOLUTIONS,
                recipe_map=RECIPE_MAP,
                git_records=GIT_RECORDS,
                search_index=SEARCH_INDEX,
            )
            code, out, err = run_main(["--generate-coverage", "--support-dir", support])
        self.assertEqual(code, 0)
        for section in coverage_report.ALL_SECTIONS:
            self.assertIn("--section " + section + " -->", out)
        self.assertEqual(
            out.count("<!-- /generated -->"),
            len(coverage_report.ALL_SECTIONS),
            "one fenced block per section, so adding a section cannot silently drop one",
        )
        # Progress and its timings belong on stderr; stdout is what gets pasted.
        self.assertNotIn("coverage report:", out)
        self.assertIn("8 app entries", err)

    def index_section(self, support: str) -> str:
        code, out, _ = run_main(["--section", "index", "--support-dir", support])
        self.assertEqual(code, 0)
        return paragraph_containing(out, "Measured from")

    def test_the_index_is_dated_by_the_sentinel_that_names_it(self) -> None:
        with tempfile.TemporaryDirectory() as support:
            write_support_dir(support, git_records=GIT_RECORDS, search_index=SEARCH_INDEX)
            self.assertIn(SENTINEL["fetched_utc"], self.index_section(support))

    def test_an_index_its_sentinel_does_not_name_is_not_dated_by_it(self) -> None:
        # Read without `recipe_index.read_sentinel`, the old sentinel dated an index that
        # replaced the one it was written for.
        with tempfile.TemporaryDirectory() as support:
            write_support_dir(support, git_records=GIT_RECORDS, search_index=SEARCH_INDEX)
            artifacts.write_json_atomically(
                os.path.join(support, coverage_report.SEARCH_INDEX_FILENAME), SEARCH_INDEX
            )
            self.assertNotIn(SENTINEL["fetched_utc"], self.index_section(support))

    def test_one_section_reads_only_what_it_needs(self) -> None:
        with tempfile.TemporaryDirectory() as support:
            write_support_dir(support, resolutions=RESOLUTIONS, recipe_map=RECIPE_MAP)
            code, out, _ = run_main(["--section", "apps", "--support-dir", support])
        self.assertEqual(code, 0)
        self.assertIn("--section apps -->", out)
        self.assertNotIn("--section git -->", out)

    def test_unknown_section_is_fatal_before_anything_prints(self) -> None:
        with tempfile.TemporaryDirectory() as support:
            code, out, err = run_main(["--section", "apps,pins", "--support-dir", support])
        self.assertEqual(code, coverage_report.EXIT_BAD_ARGUMENTS)
        self.assertEqual(out, "")
        self.assertIn("pins", err)

    def test_missing_support_directory_is_fatal(self) -> None:
        code, out, _ = run_main(["--support-dir", "/nonexistent/downtimer-support"])
        self.assertEqual(code, coverage_report.EXIT_NO_SUPPORT_DIR)
        self.assertEqual(out, "")

    def test_a_missing_input_prints_nothing_at_all(self) -> None:
        """Fail before the first line, not between blocks: a block that pastes cleanly while its
        neighbor is absent is the same silent staleness this replaces."""
        with tempfile.TemporaryDirectory() as support:
            write_support_dir(support, resolutions=RESOLUTIONS, recipe_map=RECIPE_MAP)
            code, out, err = run_main(["--generate-coverage", "--support-dir", support])
        self.assertEqual(code, coverage_report.EXIT_UNREADABLE_GIT_RECORDS)
        self.assertEqual(out, "")
        self.assertIn("FATAL", err)

    def test_malformed_input_is_fatal_rather_than_an_empty_table(self) -> None:
        with tempfile.TemporaryDirectory() as support:
            target = os.path.join(support, coverage_report.RECIPE_MAP_FILENAME)
            with open(target, "w") as handle:
                handle.write("[]")
            code, out, _ = run_main(["--section", "apps", "--support-dir", support])
        self.assertEqual(code, coverage_report.EXIT_UNREADABLE_RECIPE_MAP)
        self.assertEqual(out, "")

    def test_flag_with_no_value_falls_back_to_the_default(self) -> None:
        self.assertEqual(coverage_report.flag_value(["--section"], "--section"), "")
        self.assertEqual(coverage_report.flag_value(["--section", "git"], "--section"), "git")
        self.assertEqual(coverage_report.flag_value([], "--section"), "")

    def test_exit_codes_ascend_in_control_flow_order(self) -> None:
        codes = [
            coverage_report.EXIT_BAD_ARGUMENTS,
            coverage_report.EXIT_NO_SUPPORT_DIR,
            coverage_report.EXIT_UNREADABLE_RECIPE_MAP,
            coverage_report.EXIT_UNREADABLE_GIT_RECORDS,
            coverage_report.EXIT_UNREADABLE_SEARCH_INDEX,
        ]
        self.assertEqual(codes, sorted(set(codes)))
        self.assertEqual(codes[0], 1)


if __name__ == "__main__":
    unittest.main()


class NextSection(unittest.TestCase):
    """The tier list is generated so it cannot drift from what the daemon found."""

    def render(self, resolutions: list) -> str:
        return coverage_report.render_next(
            {"generated_utc": "2026-09-03T00:00:00Z", "resolutions": resolutions}
        )

    def test_rows_are_grouped_by_tier_cheapest_first(self):
        output = self.render(
            [
                {"title": "hard thing", "tier": 4, "light": "git", "count": 1, "command": ""},
                {
                    "title": "easy thing",
                    "tier": 1,
                    "light": "apple",
                    "count": 2,
                    "command": "run me",
                },
            ]
        )
        self.assertLess(output.index("easy thing"), output.index("hard thing"))
        self.assertIn("Tier 1 —", output)
        self.assertIn("`run me`", output)

    def test_a_row_with_no_command_says_so(self):
        output = self.render([{"title": "t", "tier": 3, "light": "git", "count": 1, "command": ""}])
        self.assertIn("no single command", output)

    def test_an_empty_tier_gets_no_heading(self):
        output = self.render([{"title": "t", "tier": 1, "light": "git", "count": 1, "command": ""}])
        self.assertNotIn("Tier 2 —", output)

    def test_an_unrecognized_tier_is_surfaced_not_dropped(self):
        # A row with a tier nobody recognizes would otherwise vanish from the only list in this
        # document that claims to be complete.
        output = self.render([{"title": "odd one", "tier": 9, "light": "git", "count": 1}])
        self.assertIn("Unrecognized tier", output)
        self.assertIn("odd one", output)

    def test_no_findings_says_so_rather_than_printing_nothing(self):
        self.assertIn("Nothing to do", self.render([]))


class GeneratedBlockMarkers(unittest.TestCase):
    """A generated block has to announce itself in the *rendered* view, not only the source."""

    def wrapped(self) -> str:
        return coverage_report.wrap_generated(
            "git", "Measured from `x`, written now. 3 repos.\n\nbody"
        )

    def test_the_callout_is_markdown_not_an_html_comment(self):
        # The HTML comments are for machines and every renderer drops them, which left a rendered
        # preview with no sign that a block was generated at all.
        lines = self.wrapped().split("\n")
        self.assertTrue(lines[0].startswith("<!-- generated:"), "machine marker still first")
        self.assertTrue(lines[1].startswith("> "), "and a blockquote a renderer will show")
        self.assertIn("Auto-generated", lines[1])

    def test_the_callout_absorbs_the_provenance_rather_than_repeating_it(self):
        wrapped = self.wrapped()
        self.assertEqual(wrapped.count("Measured from"), 1)
        self.assertIn("written now", wrapped.split("\n")[1])

    def test_the_regeneration_command_is_in_the_callout(self):
        self.assertIn("--section git", self.wrapped().split("\n")[2])

    def test_a_blank_line_separates_the_callout_from_the_body(self):
        # Without it CommonMark's lazy continuation pulls the first body line into the quote,
        # which silently swallows a table header.
        self.assertEqual(self.wrapped().split("\n")[3], "")

    def test_the_body_survives_intact(self):
        self.assertIn("body", self.wrapped())
        self.assertTrue(self.wrapped().rstrip().endswith("<!-- /generated -->"))


class BlockingBeforeEffort(unittest.TestCase):
    """Whether a light is red is the question asked before "how much work is it".

    Ordering by tier alone put a one-command tidy-up above a per-item finding failing a light
    red, which reads as a priority claim the tier never made. `blocks_light` splits the list and
    tier orders each half, so the first heading is a to-do list and the second is a backlog.
    """

    def report(self, rows):
        return {"generated_utc": "2026-09-15T00:00:00Z", "resolutions": rows}

    def row(self, title, tier, blocks, light="git", count=1):
        return {
            "title": title,
            "tier": tier,
            "blocks_light": blocks,
            "light": light,
            "count": count,
            "command": "",
        }

    def test_a_blocking_row_precedes_a_cheaper_optional_one(self) -> None:
        rendered = coverage_report.render_next(
            self.report(
                [
                    self.row("cheap tidy-up", 1, False),
                    self.row("fails a light", 3, True),
                ]
            )
        )
        self.assertLess(
            rendered.index("fails a light"),
            rendered.index("cheap tidy-up"),
            "effort must not outrank a red light",
        )

    def test_both_headings_appear_when_both_halves_exist(self) -> None:
        rendered = coverage_report.render_next(
            self.report(
                [
                    self.row("blocking", 1, True),
                    self.row("optional", 1, False),
                ]
            )
        )
        self.assertIn(coverage_report.BLOCKING_HEADING, rendered)
        self.assertIn(coverage_report.OPTIONAL_HEADING, rendered)

    def test_the_headings_name_states_not_colors(self) -> None:
        # The palette is configurable (orange by default, red for `traffic`), so the document
        # says failing, never a hue that is true of one palette only.
        rendered = coverage_report.render_next(
            self.report([self.row("blocking", 1, True), self.row("optional", 1, False)])
        ).lower()
        for color in ("red", "green", "orange", "amber", "yellow"):
            self.assertIsNone(re.search(r"\b{}\b".format(color), rendered), color)

    def test_a_half_with_nothing_in_it_prints_no_heading(self) -> None:
        # An empty "Blocking" heading reads as a claim that something is wrong.
        rendered = coverage_report.render_next(self.report([self.row("only optional", 1, False)]))
        self.assertNotIn(coverage_report.BLOCKING_HEADING, rendered)
        self.assertIn(coverage_report.OPTIONAL_HEADING, rendered)

    def test_the_summary_counts_each_half(self) -> None:
        rendered = coverage_report.render_next(
            self.report(
                [
                    self.row("a", 1, True),
                    self.row("b", 1, False),
                    self.row("c", 2, False),
                ]
            )
        )
        self.assertIn("1 blocking a light", rendered)
        self.assertIn("2 optional", rendered)

    def test_tier_still_orders_within_a_half(self) -> None:
        rendered = coverage_report.render_next(
            self.report(
                [
                    self.row("expensive", 3, True),
                    self.row("cheap", 1, True),
                ]
            )
        )
        self.assertLess(rendered.index("cheap"), rendered.index("expensive"))

    def test_a_missing_blocks_light_key_counts_as_optional(self) -> None:
        # Absent is not blocking: a row that forgot to say must not claim a light is red.
        rendered = coverage_report.render_next(
            self.report([{"title": "silent", "tier": 1, "light": "git", "count": 1, "command": ""}])
        )
        self.assertIn(coverage_report.OPTIONAL_HEADING, rendered)
        self.assertNotIn(coverage_report.BLOCKING_HEADING, rendered)
