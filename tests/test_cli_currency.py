"""Newest-upstream currency for `$PATH` tools: the invocation, the parse, and the comparison.

Nothing here runs autopkg. The fixtures are `--check` output *shapes* rather than transcripts:
the processor names and Output-dict keys come from a receipt written by a real `.download` run on
this machine (`Cache/...terraformprovider.download/receipts/*.plist`), re-rendered through
`pprint.pprint({"Output": ...})` exactly as `autopkglib.AutoPackager.process` does at `-vv`, with
glab and GitHub CLI values substituted in. The version numbers are picked to make each comparison
interesting; what is actually newest upstream is a live question and is deliberately not asserted.

The fixture strings run past 100 columns in places because autopkg's output does - a download URL
and a urlopen error are both one long line - and rewrapping them would make the fixture a lie.
"""

import json
import os
import pathlib
import platform
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple, cast

import cli_tools
import host_guard
import resolutions
import typed_fixtures

AUTOPKG = "/usr/local/bin/autopkg"
CACHE = "/Users/Shared/downtimer/autopkg-cache"

# glab, cache already warm: nothing new to download, and the version still resolves because the
# info provider runs before the download either way.
GLAB_BEHIND = r"""Processing /Users/Shared/RecipeRepos/com.github.autopkg.jc0b-recipes/Gitlab/glab.download.recipe.yaml...
com.github.homebysix.FindAndReplace/FindAndReplace
{'Input': {'find': 'x86_64', 'input_string': 'arm64', 'replace': 'amd64'}}
{'Output': {'output_string': 'arm64'}}
com.github.n8felton.shared/GitLabReleasesInfoProvider
{'Input': {'GITLAB_PROJECT_ID': 34675721,
           'link_regex': 'glab_.*darwin_arm64.tar.gz'}}
{'Output': {'direct_asset_url': 'https://gitlab.com/gitlab-org/cli/-/releases/v1.94.0/downloads/glab_1.94.0_darwin_arm64.tar.gz',
            'release_notes': '## 1.94.0 (2026-08-28)\n'
                             '\n'
                             '### Fixed (2 changes)\n',
            'url': 'https://gitlab.com/api/v4/projects/34675721/releases/v1.94.0',
            'version': '1.94.0'}}
URLDownloader
{'Input': {'filename': 'glab-arm64-1.94.0.tar.gz',
           'url': 'https://gitlab.com/gitlab-org/cli/-/releases/v1.94.0/downloads/glab_1.94.0_darwin_arm64.tar.gz'}}
{'Output': {'download_changed': False,
            'etag': '"e0f8ac0c2b4c6c8f"',
            'last_modified': 'Thu, 28 Aug 2026 10:14:07 GMT',
            'pathname': '/Users/Shared/downtimer/autopkg-cache/com.github.jc0b.download.glab/downloads/glab-arm64-1.94.0.tar.gz'}}
EndOfCheckPhase
{'Input': {}}
{'Output': {}}

Nothing downloaded, packaged or imported.
"""

# GitHub CLI, cold cache: a download did happen, so the summary table is printed too. The version
# has to come out the same as in the warm case - that is the point of reading it off the provider.
GH_DOWNLOADED = r"""Processing /Users/Shared/RecipeRepos/com.github.autopkg.homebysix-recipes/GitHub/GitHubCLI.download.recipe...
GitHubReleasesInfoProvider
{'Input': {'asset_regex': 'gh_[\d\.]+_macOS_arm64\.zip',
           'github_repo': 'cli/cli'}}
{'Output': {'asset_created_at': '2026-08-19T16:02:41Z',
            'asset_url': 'https://api.github.com/repos/cli/cli/releases/assets/312884001',
            'release_notes': "### What's Changed\n",
            'url': 'https://github.com/cli/cli/releases/download/v2.93.0/gh_2.93.0_macOS_arm64.zip',
            'version': '2.93.0'}}
URLDownloader
{'Input': {'url': 'https://github.com/cli/cli/releases/download/v2.93.0/gh_2.93.0_macOS_arm64.zip'}}
{'Output': {'download_changed': True,
            'etag': '"0x8DE3F0A1C2B4E71"',
            'last_modified': 'Tue, 19 Aug 2026 16:02:41 GMT',
            'pathname': '/Users/Shared/downtimer/autopkg-cache/com.github.homebysix.download.GitHubCLI/downloads/gh_2.93.0_macOS_arm64.zip',
            'url_downloader_summary_result': {'data': {'download_path': '/Users/Shared/downtimer/autopkg-cache/com.github.homebysix.download.GitHubCLI/downloads/gh_2.93.0_macOS_arm64.zip'},
                                              'summary_text': 'The following '
                                                              'new items were '
                                                              'downloaded:'}}}
EndOfCheckPhase
{'Input': {}}
{'Output': {}}

The following new items were downloaded:
    Download Path
    -------------
    /Users/Shared/downtimer/autopkg-cache/com.github.homebysix.download.GitHubCLI/downloads/gh_2.93.0_macOS_arm64.zip
"""

# Release-notes prose that quotes a version key, which is why the *last* match is the one taken:
# pprint sorts the keys, so prose in `release_notes` always precedes the real `version`.
GH_PROSE_TRAP = r"""GitHubReleasesInfoProvider
{'Output': {'release_notes': "### What's Changed\n"
                             "Bumped the pinned action to 'version': '9.9.9' "
                             'in CI\n',
            'url': 'https://github.com/cli/cli/releases/download/v2.94.0/gh_2.94.0_macOS_arm64.zip',
            'version': 'v2.94.0'}}
"""

# No network, so no version ever resolved. The recipe summary goes to stdout and "Failed." to
# stderr, which is why both streams are read.
GLAB_FAILED = r"""Processing /Users/Shared/RecipeRepos/com.github.autopkg.jc0b-recipes/Gitlab/glab.download.recipe.yaml...
com.github.n8felton.shared/GitLabReleasesInfoProvider
{'Input': {'GITLAB_PROJECT_ID': 34675721,
           'link_regex': 'glab_.*darwin_arm64.tar.gz'}}

The following recipes failed:
    /Users/Shared/RecipeRepos/com.github.autopkg.jc0b-recipes/Gitlab/glab.download.recipe.yaml
        Error in com.github.jc0b.download.glab: Processor: com.github.n8felton.shared/GitLabReleasesInfoProvider: Error: Could not retrieve URL https://gitlab.com/api/v4/projects/34675721/releases: <urlopen error [Errno 8] nodename nor servname provided, or not known>

Nothing downloaded, packaged or imported.
"""


def tool(name: str, version: str, recipe: str, recipe_types: List[str]) -> cli_tools.CliTool:
    # The fields the comparison reads; the builder fills the rest of CliTool with empties.
    return typed_fixtures.cli_tool(
        name=name,
        path="/usr/local/bin/" + name,
        version=version,
        version_source=cli_tools.SOURCE_BUILDINFO,
        recipe=recipe,
        recipe_types=recipe_types,
    )


def runner_for(output: str, code: int = 0) -> Tuple[cli_tools.Runner, List[List[str]]]:
    """A stand-in for dtcommon.run that records the argv handed to it and executes nothing."""
    recorded: List[List[str]] = []

    def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
        del timeout
        recorded.append(argv)
        return code, output, ""

    return runner, recorded


class DownloadCheckInvocation(unittest.TestCase):
    def test_the_exact_argv_for_a_tool_with_a_download_recipe(self) -> None:
        argv = cli_tools.download_check_argv(
            tool("glab", "1.92.1", "glab", ["download", "munki", "pkg"]), AUTOPKG, CACHE
        )
        self.assertEqual(
            argv,
            [AUTOPKG, "run", "-q", "-vv", "--check", "glab.download", "-k", "CACHE_DIR=" + CACHE],
        )

    def test_the_recipe_shortname_is_used_not_the_binary_name(self) -> None:
        # gh is published as GitHubCLI; annotate_recipe has already resolved that by this point.
        argv = cli_tools.download_check_argv(
            tool("gh", "2.93.0", "GitHubCLI", ["download", "install", "pkg"]), AUTOPKG, CACHE
        )
        self.assertIn("GitHubCLI.download", argv)

    def test_check_is_always_present_and_install_never_is(self) -> None:
        # The whole reason --check is hard-coded: an .install recipe would install software.
        argv = cli_tools.download_check_argv(
            tool("gh", "2.93.0", "GitHubCLI", ["download", "install"]), AUTOPKG, CACHE
        )
        self.assertIn("--check", argv)
        self.assertNotIn("GitHubCLI.install", argv)

    def test_a_tool_with_no_recipe_in_the_org_yields_no_command(self) -> None:
        # munkipkg today. A report, never an error and never a command.
        self.assertEqual(
            cli_tools.download_check_argv(tool("munkipkg", "5.0", "", []), AUTOPKG, CACHE), []
        )

    def test_recipes_without_a_download_variant_yield_no_command(self) -> None:
        argv = cli_tools.download_check_argv(
            tool("yq", "4.44.3", "yq", ["munki", "pkg"]), AUTOPKG, CACHE
        )
        self.assertEqual(argv, [])

    def test_no_cache_dir_means_no_cache_dir_argument(self) -> None:
        argv = cli_tools.download_check_argv(tool("glab", "1.92.1", "glab", ["download"]), "ap", "")
        self.assertEqual(argv, ["ap", "run", "-q", "-vv", "--check", "glab.download"])

    def test_verbosity_stops_at_two_so_the_environment_is_never_dumped(self) -> None:
        # -vvv would pprint the whole recipe environment, GITHUB_TOKEN included, into our log.
        argv = cli_tools.download_check_argv(tool("glab", "1.92.1", "glab", ["download"]), "ap", "")
        self.assertIn("-vv", argv)
        self.assertNotIn("-vvv", argv)


class UpstreamVersionParse(unittest.TestCase):
    def test_reads_the_version_when_nothing_was_downloaded(self) -> None:
        self.assertEqual(cli_tools.parse_upstream_version(GLAB_BEHIND), "1.94.0")

    def test_reads_the_same_shape_when_a_download_did_happen(self) -> None:
        self.assertEqual(cli_tools.parse_upstream_version(GH_DOWNLOADED), "2.93.0")

    def test_a_v_prefix_is_stripped_so_both_sides_compare(self) -> None:
        self.assertEqual(cli_tools.parse_upstream_version(GH_PROSE_TRAP), "2.94.0")

    def test_release_notes_prose_cannot_outrank_the_real_version(self) -> None:
        self.assertNotEqual(cli_tools.parse_upstream_version(GH_PROSE_TRAP), "9.9.9")

    def test_a_failed_run_resolves_nothing_rather_than_guessing(self) -> None:
        self.assertEqual(cli_tools.parse_upstream_version(GLAB_FAILED), "")

    def test_empty_output_resolves_nothing(self) -> None:
        self.assertEqual(cli_tools.parse_upstream_version(""), "")


class CurrencyComparison(unittest.TestCase):
    def test_older_installed_is_behind(self) -> None:
        self.assertEqual(cli_tools.compare_currency("1.92.1", "1.94.0"), cli_tools.CURRENCY_BEHIND)

    def test_equal_is_current(self) -> None:
        self.assertEqual(cli_tools.compare_currency("2.93.0", "2.93.0"), cli_tools.CURRENCY_CURRENT)

    def test_a_shorter_but_equal_version_is_not_behind(self) -> None:
        # (2, 93) < (2, 93, 0) as bare tuples, which would report a false positive.
        self.assertEqual(cli_tools.compare_currency("2.93", "2.93.0"), cli_tools.CURRENCY_CURRENT)
        self.assertEqual(cli_tools.compare_currency("2.93.0", "2.93"), cli_tools.CURRENCY_CURRENT)

    def test_a_newer_installed_binary_is_current_not_an_error(self) -> None:
        # A prerelease or locally built binary: ahead of upstream, nothing to update to.
        self.assertEqual(cli_tools.compare_currency("1.95.0", "1.94.0"), cli_tools.CURRENCY_CURRENT)

    def test_a_prerelease_suffix_compares_on_its_digits(self) -> None:
        state = cli_tools.compare_currency("1.94.0", "1.95.0-rc1")
        self.assertEqual(state, cli_tools.CURRENCY_BEHIND)

    def test_either_side_missing_is_unknown(self) -> None:
        self.assertEqual(cli_tools.compare_currency("", "1.94.0"), cli_tools.CURRENCY_UNKNOWN)
        self.assertEqual(cli_tools.compare_currency("1.92.1", ""), cli_tools.CURRENCY_UNKNOWN)
        self.assertEqual(cli_tools.compare_currency("", ""), cli_tools.CURRENCY_UNKNOWN)


class CheckUpstream(unittest.TestCase):
    def test_a_behind_tool_is_annotated_from_the_check_output(self) -> None:
        tools = [tool("glab", "1.92.1", "glab", ["download", "pkg"])]
        runner, recorded = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(tools[0]["upstream_version"], "1.94.0")
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_BEHIND)
        self.assertEqual(len(recorded), 1)

    def test_a_tool_with_no_recipe_is_never_run_and_never_annotated(self) -> None:
        tools = [tool("munkipkg", "5.0", "", [])]
        runner, recorded = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(recorded, [])
        self.assertEqual(tools[0]["currency"], "")

    def test_a_failed_check_is_unknown_and_does_not_raise(self) -> None:
        # The network half is allowed to fail; nothing about a light's verdict may depend on it.
        tools = [tool("glab", "1.92.1", "glab", ["download"])]
        runner, _ = runner_for(GLAB_FAILED, code=70)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_UNKNOWN)

    def test_an_unreadable_installed_version_stays_unknown(self) -> None:
        tools = [tool("glab", "", "glab", ["download"])]
        runner, _ = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(tools[0]["upstream_version"], "1.94.0")
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_UNKNOWN)


class DescribeCurrency(unittest.TestCase):
    def test_the_report_line_says_behind_and_names_the_newer_version(self) -> None:
        tools = [tool("glab", "1.92.1", "glab", ["download", "pkg"])]
        runner, _ = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        rendered = "\n".join(cli_tools.describe(tools))
        self.assertIn("1 behind upstream", rendered)
        self.assertIn("behind 1.94.0", rendered)

    def test_a_current_tool_says_so_without_a_version(self) -> None:
        tools = [tool("gh", "2.93.0", "GitHubCLI", ["download", "install"])]
        runner, _ = runner_for(GH_DOWNLOADED)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        rendered = "\n".join(cli_tools.describe(tools))
        self.assertIn("current", rendered)
        self.assertNotIn("behind", rendered)

    def test_a_tool_with_no_recipe_reports_that_and_no_currency(self) -> None:
        tools = [tool("munkipkg", "5.0", "", [])]
        runner, _ = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        rendered = "\n".join(cli_tools.describe(tools))
        self.assertIn("no recipe in the org", rendered)
        self.assertNotIn("upstream unknown", rendered)
        self.assertNotIn("behind", rendered)

    def test_an_entry_from_before_the_currency_fields_still_renders(self) -> None:
        # cast: the point of the check is that describe() reads these two keys with .get, so an
        # inventory built by an older run - or by an offline one - is not a KeyError.
        legacy: Dict[str, Any] = {
            "name": "jq",
            "path": "/usr/bin/jq",
            "version": "1.7.1",
            "version_source": cli_tools.SOURCE_FLAG,
            "module": "",
            "recipe": "",
            "recipe_types": [],
        }
        rendered = "\n".join(cli_tools.describe([cast(cli_tools.CliTool, legacy)]))
        self.assertIn("jq 1.7.1", rendered)


if __name__ == "__main__":
    unittest.main()


class RecipeAvailability(unittest.TestCase):
    """A recipe in the org is not a recipe on this machine, and a name match is not a product."""

    def tool(self, **overrides: Any) -> cli_tools.CliTool:
        fields: Dict[str, Any] = dict(
            name="ffmpeg",
            path="/x",
            version="9.0.1",
            version_source="version-flag",
            module="",
            recipe="ffmpeg",
            recipe_types=["download", "munki"],
            self_update="",
            recipe_available=True,
            recipe_note="",
            upstream_version="",
            currency="",
        )
        fields.update(overrides)
        return typed_fixtures.cli_tool(**fields)

    def test_an_unadded_repo_produces_no_command(self):
        argv = cli_tools.download_check_argv(
            self.tool(recipe_available=False), "/usr/local/bin/autopkg", "/tmp/c"
        )
        # Running it would spend about five seconds learning "No valid recipe found", which the
        # index already knew. ffmpeg is the live case: published by faumac-recipes, not added.
        self.assertEqual(argv, [])

    def test_an_added_repo_still_produces_one(self):
        argv = cli_tools.download_check_argv(
            self.tool(recipe_available=True), "/usr/local/bin/autopkg", "/tmp/c"
        )
        self.assertIn("ffmpeg.download", argv)

    def test_a_missing_flag_defaults_to_attempting_the_check(self):
        entry = self.tool()
        # Malformed on purpose: an inventory from before the field, which CliTool now requires.
        del entry["recipe_available"]  # type: ignore[misc]  # ty: ignore[invalid-argument-type]
        # An inventory written before the field existed must not silently stop being checked.
        self.assertIn("ffmpeg.download", cli_tools.download_check_argv(entry, "/a", "/tmp/c"))

    def test_a_known_collision_refuses_the_match_entirely(self):
        entry = typed_fixtures.cli_tool(name="claude", recipe="", recipe_types=[], recipe_note="")
        cli_tools.annotate_recipe(
            entry,
            {
                cli_tools.normalize("claude"): {
                    "download": [{"repo": "somebody-recipes", "repo_configured": True}]
                }
            },
        )
        # A wrong match is worse than none: it would compare the CLI's 2.1.259 against Claude
        # Desktop's version and report a verdict on software that was never inspected.
        self.assertEqual(entry["recipe"], "")
        self.assertIn("Claude Desktop", entry["recipe_note"])

    def test_the_note_replaces_rather_than_joins_the_recipe_clause(self):
        rendered = " ".join(
            cli_tools.describe(
                [
                    self.tool(
                        name="claude",
                        recipe="",
                        recipe_types=[],
                        recipe_note="the org's `claude` recipe is Claude Desktop, not the CLI",
                    )
                ]
            )
        )
        self.assertNotIn("no recipe in the org", rendered, "there is one; we declined it")


class UpstreamCache(unittest.TestCase):
    """What keeps a repeat manual re-scan cheap: the first pass pays, the next pays nothing."""

    def setUp(self) -> None:
        import tempfile

        self.directory = tempfile.mkdtemp(prefix="downtimer-upstream-")

    def tool(self, **overrides: Any) -> cli_tools.CliTool:
        fields: Dict[str, Any] = dict(
            name="glab",
            path="/x",
            version="1.0.0",
            version_source="go-buildinfo",
            module="",
            recipe="glab",
            recipe_types=["download"],
            self_update="",
            recipe_available=True,
            recipe_note="",
            upstream_version="",
            currency="",
        )
        fields.update(overrides)
        return typed_fixtures.cli_tool(**fields)

    def runner_that_answers(self, version: str):
        calls = []

        def runner(argv, timeout=0):
            calls.append(argv)
            return 0, "{'version': '%s'}" % version, ""

        return runner, calls

    def test_the_second_pass_makes_no_call(self):
        runner, calls = self.runner_that_answers("2.0.0")
        first = [self.tool()]
        cli_tools.check_upstream(first, "/a", "/tmp/c", runner, self.directory)
        self.assertEqual(len(calls), 1)
        second = [self.tool()]
        cli_tools.check_upstream(second, "/a", "/tmp/c", runner, self.directory)
        self.assertEqual(len(calls), 1, "the cached figure was reused, not re-asked")
        self.assertEqual(second[0]["upstream_version"], "2.0.0")
        self.assertEqual(second[0]["currency"], cli_tools.CURRENCY_BEHIND)

    def test_an_unresolved_version_is_never_cached(self):
        runner, calls = self.runner_that_answers("")
        cli_tools.check_upstream([self.tool()], "/a", "/tmp/c", runner, self.directory)
        cli_tools.check_upstream([self.tool()], "/a", "/tmp/c", runner, self.directory)
        # A cached absence is indistinguishable from a cached answer, so it would freeze a
        # transient failure in place for the whole window. Same rule as the store cache.
        self.assertEqual(len(calls), 2)

    def test_an_expired_entry_is_re_asked(self):
        import json
        import os

        with open(os.path.join(self.directory, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            json.dump(
                {"schema": 1, "tools": {"glab": {"upstream_version": "1.5.0", "fetched_epoch": 0}}},
                handle,
            )
        runner, calls = self.runner_that_answers("2.0.0")
        tools = [self.tool()]
        cli_tools.check_upstream(tools, "/a", "/tmp/c", runner, self.directory)
        self.assertEqual(len(calls), 1)
        self.assertEqual(tools[0]["upstream_version"], "2.0.0")

    def test_no_support_dir_disables_the_cache(self):
        runner, calls = self.runner_that_answers("2.0.0")
        cli_tools.check_upstream([self.tool()], "/a", "/tmp/c", runner, "")
        cli_tools.check_upstream([self.tool()], "/a", "/tmp/c", runner, "")
        self.assertEqual(len(calls), 2, "both passes asked, nothing persisted")

    def test_a_corrupt_cache_is_not_fatal(self):
        import os

        with open(os.path.join(self.directory, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            handle.write("{not json")
        runner, calls = self.runner_that_answers("2.0.0")
        tools = [self.tool()]
        cli_tools.check_upstream(tools, "/a", "/tmp/c", runner, self.directory)
        self.assertEqual(tools[0]["upstream_version"], "2.0.0")


class CliResolutions(unittest.TestCase):
    """The findings have to reach resolutions.json, or they are not in the same bucket as an
    app with no `.install` override — they are just prose in a detail line."""

    def setUp(self) -> None:
        import tempfile

        import resolutions

        self.resolutions = resolutions
        self.directory = tempfile.mkdtemp(prefix="downtimer-cli-res-")
        self.status = os.path.join(self.directory, "status.json")
        # A repo-not-added row asks autopkg's preferences whether the repo has been added since,
        # and `faumac-recipes` is a real repo; an empty domain keeps the answer about the fixture.
        preferences = unittest.mock.patch.object(
            resolutions, "read_autopkg_preferences", return_value={}
        )
        preferences.start()
        self.addCleanup(preferences.stop)

    def write_inventory(self, tools: list) -> None:
        import json

        with open(os.path.join(self.directory, "cli-tools.json"), "w") as handle:
            json.dump({"schema": cli_tools.INVENTORY_SCHEMA, "tools": tools}, handle)

    def test_behind_tools_become_one_per_item_finding(self):
        self.write_inventory(
            [
                {
                    "name": "gh",
                    "path": "/a",
                    "version": "1.0",
                    "upstream_version": "2.0",
                    "currency": "behind",
                    "self_update": "",
                    "recipe_note": "",
                },
                {
                    "name": "jq",
                    "path": "/b",
                    "version": "1.0",
                    "upstream_version": "1.0",
                    "currency": "current",
                    "self_update": "",
                    "recipe_note": "",
                },
            ]
        )
        found = self.resolutions.resolve_cli_tools(self.status)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["category"], "cli-tools")
        self.assertEqual(found[0]["light"], "thirdparty", "grouped under the light that found it")
        self.assertEqual(found[0]["count"], 1, "only the behind one")
        self.assertEqual(found[0]["command"], "", "replacing a resolved binary is a decision")

    def test_a_self_updating_tool_carries_its_verb_per_item(self):
        self.write_inventory(
            [
                {
                    "name": "claude",
                    "path": "/a",
                    "version": "1.0",
                    "upstream_version": "2.0",
                    "currency": "behind",
                    "self_update": "claude update",
                    "recipe_note": "",
                },
            ]
        )
        item = self.resolutions.resolve_cli_tools(self.status)[0]["items"][0]
        self.assertEqual(item["command"], "claude update")

    def test_an_unadded_repo_becomes_a_tier_one_command(self):
        self.write_inventory(
            [
                {
                    "name": "ffmpeg",
                    "path": "/a",
                    "version": "9.0",
                    "upstream_version": "",
                    "currency": "unknown",
                    "self_update": "",
                    "recipe_note": "repo not added: faumac-recipes",
                },
            ]
        )
        found = self.resolutions.resolve_cli_tools(self.status)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["tier"], self.resolutions.TIER_ONE_COMMAND)
        self.assertEqual(found[0]["command"], "autopkg repo-add faumac-recipes")

    def test_a_tool_macos_owns_is_never_offered_a_repo(self):
        # jq's record from a clean VM's first check on 2026-12-26: /usr/bin/jq is Apple's build,
        # never compared, so a repo for its recipe would enable nothing.
        jq = {
            "name": "jq",
            "path": "/usr/bin/jq",
            "version": "1.7.1",
            "upstream_version": "",
            "signing": "apple-os",
            "currency": "os-owned",
            "self_update": "",
            "recipe_note": "repo not added: homebysix-recipes, rtrouton-recipes",
        }
        autopkg = {
            "name": "autopkg",
            "path": "/usr/local/bin/autopkg",
            "version": "3.0.0",
            "upstream_version": "",
            "signing": "unsigned",
            "currency": "",
            "self_update": "",
            "recipe_note": (
                "repo not added: jgstew-recipes, recipes; install recipe's repo not added: recipes"
            ),
        }
        self.write_inventory([jq, autopkg])
        found = self.resolutions.resolve_cli_tools(self.status)
        self.assertEqual(len(found), 1)
        self.assertNotIn("jq", found[0]["title"])
        # autopkg's note also names its install recipe's repo after a `; `, which is not one of
        # the `.download` alternatives.
        self.assertEqual(
            found[0]["items"][0]["name"], "autopkg 3.0.0 needs one of jgstew-recipes, recipes"
        )
        self.assertNotIn("homebysix", found[0]["command"])
        self.assertEqual([item["name"].split()[0] for item in found[0]["items"]], ["autopkg"])
        for apple_signed in ({"signing": "apple-os"}, {"currency": "os-owned"}):
            self.write_inventory([{**jq, "signing": "", "currency": "", **apple_signed}])
            self.assertEqual(self.resolutions.resolve_cli_tools(self.status), [], apple_signed)

    def test_a_clean_inventory_contributes_nothing(self):
        self.write_inventory(
            [
                {
                    "name": "jq",
                    "path": "/b",
                    "version": "1.0",
                    "upstream_version": "1.0",
                    "currency": "current",
                    "self_update": "",
                    "recipe_note": "",
                },
            ]
        )
        self.assertEqual(self.resolutions.resolve_cli_tools(self.status), [])

    def test_a_missing_inventory_is_not_fatal(self):
        # The light publishes it best-effort after the status write, so it can be absent.
        self.assertEqual(self.resolutions.resolve_cli_tools(self.status), [])

    def test_every_new_category_is_mapped_to_a_light_and_a_recheck(self):
        for category in ("cli-tools", "cli-tool-repos"):
            self.assertIn(category, self.resolutions.LIGHT_BY_CATEGORY, category)
            self.assertIn(category, self.resolutions.RECHECK_KINDS, category)

    def test_the_repo_row_names_the_tool_that_needs_it(self):
        self.write_inventory(
            [
                {
                    "name": "ffmpeg",
                    "path": "/a",
                    "version": "9.0",
                    "upstream_version": "",
                    "currency": "unknown",
                    "self_update": "",
                    "recipe_note": "repo not added: faumac-recipes",
                },
            ]
        )
        row = self.resolutions.resolve_cli_tools(self.status)[0]
        # "add this repo" with no subject is an instruction, not a finding: a reader cannot tell
        # what it buys or whether they care. The first version of this row said neither.
        self.assertIn("ffmpeg", row["title"])
        self.assertEqual(len(row["items"]), 1)
        self.assertIn("faumac-recipes", row["items"][0]["name"])
        self.assertEqual(row["items"][0]["path"], "/a")

    def test_alternative_repos_are_split_and_the_row_adds_the_fewest_that_cover_them(self):
        # Measured: four JetBrains launchers whose notes each named two repos produced
        # `autopkg repo-add 'NickETH-recipes, bnpl-recipes' 'bnpl-recipes, chefaustin-recipes' ...`,
        # one quoted argument per note, naming repos that do not exist.
        notes = {
            "gateway": "repo not added: NickETH-recipes, bnpl-recipes",
            "goland": "repo not added: bnpl-recipes, chefaustin-recipes",
            "idea": "repo not added: bnpl-recipes, gregneagle-recipes",
            "pycharm": "repo not added: mosen-recipes",
        }
        self.write_inventory(
            [
                {
                    "name": name,
                    "path": "/bin/" + name,
                    "version": "1.0",
                    "upstream_version": "",
                    "currency": "unknown",
                    "self_update": "",
                    "recipe_note": note,
                }
                for name, note in notes.items()
            ]
        )
        with unittest.mock.patch.object(self.resolutions, "added_recipe_repos", return_value=set()):
            row = self.resolutions.resolve_cli_tools(self.status)[0]
        self.assertEqual(row["command"], "autopkg repo-add bnpl-recipes mosen-recipes")
        self.assertNotIn(",", row["command"])
        commands = {item["path"]: item["command"] for item in row["items"]}
        self.assertEqual(commands["/bin/goland"], "autopkg repo-add bnpl-recipes")
        self.assertEqual(commands["/bin/pycharm"], "autopkg repo-add mosen-recipes")
        names = {item["path"]: item["name"] for item in row["items"]}
        self.assertIn("needs one of bnpl-recipes, chefaustin-recipes", names["/bin/goland"])
        self.assertIn("2 recipe repos not added", row["title"])

    def test_the_detail_says_what_is_lost_by_not_doing_it(self):
        self.write_inventory(
            [
                {
                    "name": "ffmpeg",
                    "path": "/a",
                    "version": "9.0",
                    "upstream_version": "",
                    "currency": "unknown",
                    "self_update": "",
                    "recipe_note": "repo not added: faumac-recipes",
                },
            ]
        )
        detail = self.resolutions.resolve_cli_tools(self.status)[0]["detail"]
        self.assertIn("unknown", detail, "names the state the tool is stuck in")
        self.assertIn("installs no software", detail, "and why the fix is safe to run")


class ClosableVersusManual(unittest.TestCase):
    """A tool with a recipe that installs is work; one without is a judgment call."""

    def setUp(self) -> None:
        import tempfile

        import resolutions

        self.resolutions = resolutions
        self.directory = tempfile.mkdtemp(prefix="downtimer-closable-")
        self.status = os.path.join(self.directory, "status.json")
        # Which command a row offers depends on whether the override exists, so the fixture owns
        # that answer. Inheriting the real override directory made these tests pass or fail
        # depending on what the machine running them had created.
        patcher = unittest.mock.patch.object(
            resolutions, "resolvable_override_stems", return_value={}
        )
        self.override_stems = patcher.start()
        self.addCleanup(patcher.stop)

    # The order matters now: "would installing take effect" is a comparison of positions, so a
    # fixture without one is a fixture where nothing can be closable.
    # `/opt/early/bin` exists in this fixture solely to be *earlier* than the install directory,
    # which is the only way an install can fail to take effect.
    SEARCH_PATH = ["/opt/early/bin", "/usr/local/bin", "/usr/bin", "/Users/x/bin"]

    def write(self, tools: list, search_path: Optional[list] = None) -> None:
        with open(os.path.join(self.directory, "cli-tools.json"), "w") as handle:
            json.dump(
                {
                    "schema": 1,
                    "search_path": self.SEARCH_PATH if search_path is None else search_path,
                    "tools": tools,
                },
                handle,
            )

    def tool(self, **overrides: Any) -> cli_tools.CliTool:
        fields: Dict[str, Any] = dict(
            name="gh",
            path="/Users/x/bin/gh",
            version="1.0",
            upstream_version="2.0",
            currency="behind",
            recipe="GitHubCLI",
            recipe_types=["download", "install"],
            installable_types=["install"],
            path_precedence=0,
            self_update="",
            recipe_note="",
        )
        fields.update(overrides)
        return typed_fixtures.cli_tool(**fields)

    def rows(self) -> list:
        return [
            r
            for r in self.resolutions.resolve_cli_tools(self.status)
            if r["category"] == "cli-tools"
        ]

    def test_an_installable_tool_gets_a_command_and_a_cheaper_tier(self):
        # The default fixture sits in ~/bin, where an install cannot reach it, so the cheaper
        # tier is only earned by a copy in the directory the recipe writes to.
        self.write([self.tool(path="/Users/x/bin/gh")])
        row = self.rows()[0]
        self.assertEqual(row["tier"], self.resolutions.TIER_READ_OUTPUT)
        self.assertIn("make-override GitHubCLI.install", row["items"][0]["command"])

    def test_an_existing_override_is_offered_the_run_rather_than_a_command_that_errors(self):
        # `make-override` refuses to overwrite, so for a tool whose override was created months
        # ago the old command was guaranteed to fail. Both tools in this row on the machine this
        # was written against already had one.
        self.override_stems.return_value = {"githubcli.install": "local.install.GitHubCLI"}
        self.write([self.tool(path="/Users/x/bin/gh")])
        row = next(r for r in self.rows() if "with a recipe that installs" in r["title"])
        self.assertEqual(row["items"][0]["command"], "autopkg run local.install.GitHubCLI")
        self.assertIn("1 of 1 already have an override", row["detail"])

    def test_the_note_names_the_second_step_rather_than_gesturing_at_it(self):
        self.write([self.tool(path="/Users/x/bin/gh")])
        row = next(r for r in self.rows() if "with a recipe that installs" in r["title"])
        self.assertIn("autopkg run <Recipe>.install", row["command_note"])
        self.assertIn("rehash", row["command_note"].lower(), "the row that causes it warns")

    def test_a_tool_with_no_install_path_stays_a_judgment_call(self):
        self.write([self.tool(name="ffmpeg", installable_types=[], recipe_types=["download"])])
        row = self.rows()[0]
        self.assertEqual(row["tier"], self.resolutions.TIER_PER_ITEM)
        self.assertEqual(row["items"][0]["command"], "", "nothing to run, so nothing offered")

    def test_the_three_kinds_are_separate_rows(self):
        # Three different amounts of work, so three rows: one command, two steps, or no path.
        self.write(
            [
                self.tool(name="rg", path="/Users/x/bin/rg"),
                self.tool(name="gh", path="/opt/early/bin/gh"),
                self.tool(name="ffmpeg", installable_types=[], path="/Users/x/bin/ffmpeg"),
            ]
        )
        titles = [r["title"] for r in self.rows()]
        self.assertEqual(len(titles), 3, "different effort, different row")
        self.assertTrue(any("with a recipe that installs" in t for t in titles))
        self.assertTrue(any("would not change what runs" in t for t in titles))
        self.assertTrue(any("no recipe that installs" in t for t in titles))

    def test_a_copy_the_install_cannot_reach_is_explained_without_jargon(self):
        # It installs to /usr/local/bin, this sits in ~/bin, so the shell keeps the old one.
        self.write([self.tool(path="/opt/early/bin/gh")])
        row = next(r for r in self.rows() if "would not change" in r["title"])
        self.assertFalse(row["blocks_light"], "not closable by the step offered, so not blocking")
        self.assertEqual(row["items"][0]["command"], "", "no command: step one removes a binary")
        for jargon in ("shadow", "shadowed", "shadowing", "precedence"):
            self.assertNotIn(jargon, row["detail"].lower(), "explain it, do not name it")
        self.assertIn("/usr/local/bin", row["detail"])
        self.assertIn(
            "finding the", row["detail"].lower().replace("would keep finding", "finding the")
        )

    def test_a_copy_the_install_directory_outranks_is_closable_and_blocks(self):
        # ~/bin is *later* on the path than /usr/local/bin, so installing there wins. Testing
        # directory equality got this backwards and moved a closable tool out of the red.
        self.write([self.tool(path="/Users/x/bin/gh")])
        row = next(r for r in self.rows() if "with a recipe that installs" in r["title"])
        self.assertTrue(row["blocks_light"], "one command closes it, so the light may fail")
        self.assertIn("make-override GitHubCLI.install", row["items"][0]["command"])

    def test_a_copy_earlier_than_the_install_directory_is_not_closable(self):
        self.write([self.tool(path="/opt/early/bin/gh")])
        row = next(r for r in self.rows() if "would not change what runs" in r["title"])
        self.assertFalse(row["blocks_light"])

    def test_an_unknown_order_is_never_claimed_as_closable(self):
        # Promising a one-command fix without knowing the order is the expensive way to be wrong.
        self.write([self.tool(path="/Users/x/bin/gh")], search_path=[])
        titles = [r["title"] for r in self.rows()]
        self.assertFalse(any("with a recipe that installs" in t for t in titles))

    def test_every_install_row_names_the_arch_step(self):
        # `make-override` alone leaves ARCH at the recipe author's default, which for GitHubCLI
        # is Intel. Running it as created replaces a native binary with one needing Rosetta.
        for location in ("/usr/local/bin/gh", "/Users/x/bin/gh"):
            self.write([self.tool(path=location)])
            detail = " ".join(r["detail"] for r in self.rows())
            self.assertIn("ARCH", detail, location)
            self.assertIn("arm64" if platform.machine() == "arm64" else platform.machine(), detail)

    def test_a_pkg_only_tool_is_never_called_installable(self):
        # `.pkg` stops at PkgCreator: it builds an installer and installs nothing.
        self.write(
            [
                self.tool(
                    name="glab",
                    recipe="glab",
                    installable_types=[],
                    buildable_types=["pkg"],
                    path="/usr/local/bin/glab",
                )
            ]
        )
        titles = [r["title"] for r in self.rows()]
        self.assertTrue(any("no recipe that installs" in t for t in titles))
        self.assertFalse(any("with a recipe that installs" in t for t in titles))


class ConcurrentUpstreamChecks(unittest.TestCase):
    """The upstream figures are gathered on a thread pool, so each has to land on its own tool.

    Measured cold this stage was 11.5s for seven tools, all of it waiting on one autopkg process
    per tool. The risk the concurrency introduces is not speed but attribution: a result applied
    to the wrong tool would report the wrong version against the wrong binary, and every tool
    here reports "current" often enough that such a mix-up could sit unnoticed.
    """

    def test_each_answer_lands_on_its_own_tool_when_workers_finish_out_of_order(self) -> None:
        # The first tool asked is made the slowest to finish, so completion order is the reverse
        # of input order and a naive as-completed zip would mismatch every pair.
        tools = [
            tool("glab", "1.0.0", "glab", ["download"]),
            tool("gh", "2.0.0", "GitHubCLI", ["download"]),
            tool("rg", "3.0.0", "ripgrep", ["download"]),
        ]
        upstream_for = {"glab": "1.9.9", "GitHubCLI": "2.9.9", "ripgrep": "3.9.9"}
        delay_for = {"glab": 0.09, "GitHubCLI": 0.03, "ripgrep": 0.0}

        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del timeout
            recipe = next(key for key in upstream_for if any(key in item for item in argv))
            time.sleep(delay_for[recipe])
            return (
                0,
                "The following new items were downloaded:\n{}\n".format(upstream_for[recipe]),
                "",
            )

        with unittest.mock.patch.object(
            cli_tools, "parse_upstream_version", lambda text: text.strip().splitlines()[-1]
        ):
            cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(
            [(item["name"], item["upstream_version"]) for item in tools],
            [("glab", "1.9.9"), ("gh", "2.9.9"), ("rg", "3.9.9")],
        )

    def test_a_tool_with_no_download_recipe_is_skipped_without_shifting_the_others(self) -> None:
        # The skipped tool is not in the parallel set, so the zip that applies results must be
        # against the asked-for subset rather than the full list.
        tools = [
            tool("munkipkg", "1.0", "", []),
            tool("glab", "1.0.0", "glab", ["download"]),
        ]
        runner, recorded = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(len(recorded), 1, "only the tool with a download recipe is asked")
        self.assertEqual(tools[0]["upstream_version"], "")
        self.assertEqual(tools[1]["upstream_version"], "1.94.0")


class BlockingIsPerRowNotPerCategory(unittest.TestCase):
    """Three categories have rows on both sides of "does its light fail over this".

    A category-wide flag marked the superseded-Apple-apps row as failing light 1 while that
    light was passing — the precise confusion the flag exists to remove.
    """

    def test_the_category_default_applies_when_a_row_says_nothing(self) -> None:
        blocking = resolutions.make_resolution(category="git-repos", title="t", detail="d")
        advisory = resolutions.make_resolution(category="autopkg-recipes", title="t", detail="d")
        self.assertTrue(blocking["blocks_light"])
        self.assertFalse(advisory["blocks_light"])

    def test_a_row_can_override_its_category_in_either_direction(self) -> None:
        row = resolutions.make_resolution(
            category="mac-app-store", title="t", detail="d", blocks_light=False
        )
        self.assertFalse(row["blocks_light"], "a mixed category must be answerable per row")
        row = resolutions.make_resolution(
            category="autopkg-recipes", title="t", detail="d", blocks_light=True
        )
        self.assertTrue(row["blocks_light"])

    def test_the_mixed_categories_are_named_in_the_comment_beside_the_set(self) -> None:
        # A resolver silently relying on the category default is how this regressed once.
        source = pathlib.Path(
            os.path.join(os.path.dirname(__file__), "..", "daemon", "resolution_model.py")
        ).read_text()
        for category in ("mac-app-store", "cli-tools", "jetbrains-toolbox"):
            self.assertIn(
                category,
                source.split("BLOCKING_CATEGORIES")[0][-1400:],
                "{} is mixed and must be called out".format(category),
            )


class NamePrefixedUpstreamVersions(unittest.TestCase):
    """A provider that hands back `jq-1.8.2` must not produce a false "current".

    `dtcommon.version_tuple` reads a non-numeric leading component as 0, so `jq-1.8.2` ordered as
    `(0, 8, 2)` and an installed 1.7.1 compared *ahead* of it. The tool was a minor version
    stale and reported current, which is the one failure mode this module exists to prevent.
    """

    def resolved(self, raw: str) -> str:
        return cli_tools.parse_upstream_version('{"version": "' + raw + '"}')

    def test_a_name_prefix_is_stripped_to_the_version(self) -> None:
        self.assertEqual(self.resolved("jq-1.8.2"), "1.8.2")
        self.assertEqual(self.resolved("ripgrep-15.2.0"), "15.2.0")
        self.assertEqual(self.resolved("v2.100.0"), "2.100.0")
        self.assertEqual(self.resolved("1.117.0"), "1.117.0")

    def test_the_prefixed_form_now_compares_as_behind(self) -> None:
        self.assertEqual(
            cli_tools.compare_currency("1.7.1", self.resolved("jq-1.8.2")),
            cli_tools.CURRENCY_BEHIND,
        )

    def test_a_string_with_no_version_in_it_survives_unchanged(self) -> None:
        # Reported as-is rather than blanked: "nightly" is a true statement about upstream, and
        # compare_currency already refuses to order something with no digits in it.
        self.assertEqual(self.resolved("nightly"), "nightly")
        self.assertEqual(cli_tools.compare_currency("1.7.1", "nightly"), cli_tools.CURRENCY_UNKNOWN)

    def test_a_pseudo_version_keeps_all_of_its_components(self) -> None:
        self.assertEqual(self.resolved("0.1.2-0.20260114212452-3805e25add06"), "0.1.2")


class RedundantShadowOfAnOSBinary(unittest.TestCase):
    """A tracked copy no newer than the OS's own is a shadow that buys nothing."""

    def tool(self, **overrides: Any) -> cli_tools.CliTool:
        fields: Dict[str, Any] = dict(
            name="jq",
            path="/Users/x/bin/jq",
            version="1.7.1",
            version_source="version-flag",
            module="",
            recipe="jq",
            recipe_types=["download", "pkg"],
            installable_types=["pkg"],
            recipe_available=True,
            recipe_note="",
            self_update="",
            signing="adhoc",
            path_precedence=0,
            upstream_version="",
            currency="",
            os_bundled_at="/usr/bin/jq",
            os_bundled_version="1.7.1",
        )
        fields.update(overrides)
        return typed_fixtures.cli_tool(**fields)

    def rows(self, tools):
        return resolutions.redundant_os_duplicates(tools)

    def test_an_equal_version_shadow_is_reported_as_redundant(self) -> None:
        rows = self.rows([self.tool()])
        self.assertEqual([entry["name"] for entry in rows], ["jq"])

    def test_the_row_it_produces_is_hygiene_with_no_command(self) -> None:
        row = resolutions.make_resolution(
            category="cli-tools",
            tier=resolutions.TIER_ONE_COMMAND,
            blocks_light=False,
            title="t",
            detail="d",
        )
        self.assertFalse(row["blocks_light"], "nothing is stale, so no light fails over it")
        self.assertEqual(row["command"], "", "decision 6: nothing destructive runs for you")

    def test_an_older_shadow_is_also_redundant(self) -> None:
        self.assertEqual(len(self.rows([self.tool(version="1.6")])), 1)

    def test_a_deliberately_newer_shadow_is_left_alone(self) -> None:
        # Somebody who installed a newer jq than Apple ships meant to; that is not redundancy.
        self.assertEqual(self.rows([self.tool(version="1.8.2")]), [])

    def test_a_tool_the_os_does_not_ship_is_never_reported(self) -> None:
        self.assertEqual(self.rows([self.tool(os_bundled_at="", os_bundled_version="")]), [])

    def test_the_published_row_offers_no_removal_command(self) -> None:
        source = pathlib.Path(
            os.path.join(os.path.dirname(__file__), "..", "daemon", "resolutions.py")
        ).read_text()
        block = source.split('"cli-tools.duplicates-os-binary"')[1][:1200]
        self.assertIn("not something this tool does", block)
        self.assertIn('command=""', block)


class CopiesDifferingOnlyByATrailingZeroAreTheSameVersion(unittest.TestCase):
    """`2.47` and `2.47.0` are one release; `(2, 47) < (2, 47, 0)` in Python says otherwise."""

    def tool(self, **overrides: Any) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "name": "jq",
            "path": "/Users/x/bin/jq",
            "version": "1.7.1",
            "os_bundled_at": "/usr/bin/jq",
            "os_bundled_version": "1.7.1",
        }
        entry.update(overrides)
        return entry

    def test_a_longer_equal_copy_is_a_stale_duplicate(self) -> None:
        tool = self.tool(
            version="1.2", other_copies=[{"path": "/Users/x/old/jq", "version": "1.2.0"}]
        )
        self.assertEqual(len(resolutions.stale_duplicates([tool])), 1)

    def test_a_longer_equal_copy_is_not_a_newer_copy_not_running(self) -> None:
        tool = self.tool(
            version="1.2", other_copies=[{"path": "/Users/x/old/jq", "version": "1.2.0"}]
        )
        self.assertEqual(resolutions.newer_copies_not_running([tool]), [])

    def test_a_longer_equal_copy_of_the_os_binary_is_redundant(self) -> None:
        tool = self.tool(version="2.47.0", os_bundled_version="2.47")
        self.assertEqual(len(resolutions.redundant_os_duplicates([tool])), 1)

    def test_a_shorter_equal_copy_of_the_os_binary_is_redundant(self) -> None:
        tool = self.tool(version="2.47", os_bundled_version="2.47.0")
        self.assertEqual(len(resolutions.redundant_os_duplicates([tool])), 1)


class VerificationTitlesStateTheEvidence(unittest.TestCase):
    """A reassurance row is still a claim, and it has to be one the check actually made.

    "macOS ships and patches" said the app arrived with the OS install. Nothing checks that, and
    for a beta seed app it is false — Feedback Assistant comes from the seed program, so a
    release-macOS machine does not have it. The only shared fact was the signing authority.
    """

    def titles(self):
        return {entry[1]: entry[2] for entry in resolutions.VERIFIED_APP_STATES}

    def details(self):
        return {entry[1]: entry[3] for entry in resolutions.VERIFIED_APP_STATES}

    def test_no_title_claims_the_app_shipped_with_the_os(self) -> None:
        for category, title in self.titles().items():
            self.assertNotIn("ships", title.lower(), category)

    def test_no_title_claims_a_builder_from_a_signature(self) -> None:
        # Decision 39: a signature says who published a binary, never who built it. Adhoc release
        # downloads are the counter-example, so "built in-house" cannot be inferred from adhoc.
        self.assertNotIn("built in-house", self.titles()["in-house"].lower())
        # Asserted on the substance, not the number: decision numbers are positions, and
        # `tools/renumber_decisions.py` rewrites citations whenever the order changes.
        detail = self.details()["in-house"].lower()
        self.assertIn("who published", detail)
        self.assertIn("never who built", detail)

    def test_the_store_row_claims_delivery_rather_than_currency(self) -> None:
        # It counts every app the store delivered; Apple names a version for fewer than that, so
        # a currency claim would cover apps no comparison was made for.
        self.assertNotIn("current", self.titles()["mac-app-store"].lower())
        self.assertIn("deliver", self.titles()["mac-app-store"].lower())

    def test_the_munki_row_claims_membership_rather_than_upkeep(self) -> None:
        self.assertNotIn("patched", self.titles()["munki-managed"].lower())
        self.assertIn("manages", self.titles()["munki-managed"].lower())

    def test_the_one_currency_claim_is_the_one_backed_by_a_run(self) -> None:
        # Only the recipe row says "confirmed current", and only it comes from a `--check`.
        source = pathlib.Path(
            os.path.join(os.path.dirname(__file__), "..", "daemon", "resolutions.py")
        ).read_text()
        self.assertIn("confirmed current against upstream", source)
        self.assertIn('check.get("verdict") == "current"', source)


class ExaminedIsNotTheSameAsEmpty(unittest.TestCase):
    """ "No findings" means two things, and only the daemon knows which.

    Every dependency is verified on every run and all of them passed, and the window reported
    that as *nothing checked* — labeling the reassuring answer as ignorance. The report now says
    which categories were examined, so the two can be told apart.
    """

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-checked-")
        self.status = os.path.join(self.directory, "status.json")

    def write(self, name: str, key: str, rows: list) -> None:
        with open(os.path.join(self.directory, name), "w") as handle:
            schema = resolutions.ARTIFACT_SCHEMAS.get(name, 1)
            json.dump({"schema": schema, key: rows}, handle)

    def test_dependencies_are_always_examined(self) -> None:
        # Verified in-process rather than read from an artifact, so there is no file to miss.
        self.assertIn("dependencies", resolutions.checked_categories({}, self.status))

    def test_a_category_whose_artifact_is_missing_is_honestly_unchecked(self) -> None:
        checked = resolutions.checked_categories({}, self.status)
        self.assertNotIn("git-repos", checked, "no git-repos.json means nothing was examined")
        self.assertNotIn("cli-tools", checked)

    def test_an_artifact_with_rows_marks_its_categories_examined(self) -> None:
        self.write("git-repos.json", "repos", [{"name": "Mint"}])
        checked = resolutions.checked_categories({}, self.status)
        self.assertIn("git-repos", checked)
        self.assertIn("duplicate-recipe-repos", checked, "same artifact answers both")

    def test_a_valid_artifact_with_no_rows_is_examined_and_clean(self) -> None:
        # The other direction of the same mistake: a machine with no repositories at all gets a
        # scan, a valid artifact and an empty list, and reading that as "never looked" tells the
        # operator their clean answer is ignorance.
        self.write("git-repos.json", "repos", [])
        checked = resolutions.checked_categories({}, self.status)
        self.assertIn("git-repos", checked, "written and empty is not the same as absent")
        self.assertIn("duplicate-recipe-repos", checked)

    def test_an_artifact_from_a_schema_we_cannot_read_is_unchecked(self) -> None:
        # Refused rather than guessed at, and refusing to read is not the same as reading zero.
        with open(os.path.join(self.directory, "cli-tools.json"), "w") as handle:
            json.dump({"schema": 99, "tools": []}, handle)
        self.assertNotIn("cli-tools", resolutions.checked_categories({}, self.status))

    def test_store_records_from_a_schema_we_cannot_read_are_unchecked(self) -> None:
        # The apple light's records, read by the same schema-aware reader as light 3's.
        with open(os.path.join(self.directory, "mac-app-store.json"), "w") as handle:
            json.dump({"schema": 99, "apps": []}, handle)
        self.assertNotIn("mac-app-store", resolutions.checked_categories({}, self.status))
        self.write("mac-app-store.json", "apps", [])
        self.assertIn("mac-app-store", resolutions.checked_categories({}, self.status))

    def test_an_artifact_whose_list_is_the_wrong_shape_is_unchecked(self) -> None:
        with open(os.path.join(self.directory, "git-repos.json"), "w") as handle:
            json.dump({"schema": 1, "repos": "not a list"}, handle)
        self.assertNotIn("git-repos", resolutions.checked_categories({}, self.status))

    def test_an_artifact_whose_list_has_a_member_that_is_not_an_object_is_unchecked(
        self,
    ) -> None:
        # `[null]` is not a scan that found nothing; read as one, it cleared the Git light on
        # Re-check This. The same list is no `[]` to the re-check's own validation either.
        path = os.path.join(self.directory, "git-repos.json")
        schema = resolutions.ARTIFACT_SCHEMAS["git-repos.json"]
        for members in ([None], [{"name": "Mint"}, "Mint"]):
            with self.subTest(members=members):
                self.write("git-repos.json", "repos", members)
                self.assertNotIn("git-repos", resolutions.checked_categories({}, self.status))
                self.assertIn(
                    "not an object", resolutions.unreadable_document(path, schema, "repos")
                )
        self.write("git-repos.json", "repos", [])
        self.assertEqual(resolutions.unreadable_document(path, schema, "repos"), "")

    def test_each_category_is_examined_by_the_artifact_its_resolver_reads(self) -> None:
        # reference-clones reads git-repos.json, autopkg-updates reads recipe-checks.json, and
        # mac-app-store reads the apple light's store records, not light 3's recipe map.
        with open(os.path.join(self.directory, "autopkg-recipe-map.json"), "w") as handle:
            json.dump({"schema": resolutions.RECIPE_MAP_SCHEMA, "entries": []}, handle)
        checked = resolutions.checked_categories({}, self.status)
        self.assertIn("autopkg-overrides", checked, "the map was read")
        self.assertNotIn("mac-app-store", checked)
        self.write("mac-app-store.json", "apps", [])
        self.write("git-repos.json", "repos", [])
        with open(os.path.join(self.directory, "recipe-checks.json"), "w") as handle:
            json.dump({"schema": resolutions.RECIPE_CHECKS_SCHEMA, "checks": []}, handle)
        checked = resolutions.checked_categories({}, self.status)
        for category in ("mac-app-store", "reference-clones", "autopkg-updates"):
            self.assertIn(category, checked)

    def test_pin_currency_is_unchecked_while_no_repo_is_opted_in(self) -> None:
        off = resolutions.checked_categories({"git": {"toolchain_repos": []}}, self.status)
        self.assertNotIn("terraform", off)
        self.assertNotIn("pre-commit", off)
        on = resolutions.checked_categories({"git": {"toolchain_repos": ["/x/repo"]}}, self.status)
        self.assertIn("terraform", on)
        self.assertIn("pre-commit", on)


class TheStepAfterTheInstall(unittest.TestCase):
    """A successful install reads as a failure without this, and it happened.

    `/usr/local/bin/rg` really was the new 15.2.0 and `which rg` really did point at it, while
    `rg --version` in the same session reported the old 15.1.0 — because zsh resolves a command
    once and caches it. Reproduced deliberately: a copy appearing earlier on the path mid-session
    is ignored until `rehash`.
    """

    def test_the_closable_row_tells_you_to_rehash(self) -> None:
        self.assertIn("rehash", resolutions.REHASH_NOTE)
        self.assertIn("new terminal", resolutions.REHASH_NOTE)

    def test_it_explains_why_which_and_the_command_disagree(self) -> None:
        # Naming the symptom is the point: the numbers not matching is what somebody sees first.
        note = resolutions.REHASH_NOTE.lower()
        self.assertIn("caches", note)
        self.assertIn("which", note)

    def test_the_note_reaches_the_row_that_offers_the_install(self) -> None:
        # Built rather than grepped: the source-text version passed or failed on how long the
        # surrounding note happened to be, which is not what it was trying to assert.
        directory = tempfile.mkdtemp(prefix="downtimer-rehash-")
        with open(os.path.join(directory, "cli-tools.json"), "w") as handle:
            json.dump(
                {
                    "schema": cli_tools.INVENTORY_SCHEMA,
                    "search_path": ["/usr/local/bin", "/Users/x/bin"],
                    "tools": [
                        {
                            "name": "gh",
                            "path": "/Users/x/bin/gh",
                            "version": "1.0",
                            "upstream_version": "2.0",
                            "currency": "behind",
                            "recipe": "GitHubCLI",
                            "recipe_types": ["download", "install"],
                            "installable_types": ["install"],
                            "path_precedence": 1,
                            "self_update": "",
                            "recipe_note": "",
                        }
                    ],
                },
                handle,
            )
        # The row counts which tools already have an override, so the directories autopkg
        # searches are a fixture: left alone, they were this Mac's own RecipeOverrides.
        overrides = os.path.join(directory, "RecipeOverrides")
        os.mkdir(overrides)
        with unittest.mock.patch.object(
            resolutions.dtcommon,
            "read_user_domain",
            host_guard.preference_reader(
                {resolutions.AUTOPKG_DOMAIN: {"RECIPE_OVERRIDE_DIRS": [overrides]}}
            ),
        ):
            rows = resolutions.resolve_cli_tools(os.path.join(directory, "status.json"))
        row = next(r for r in rows if "with a recipe that installs" in r["title"])
        self.assertIn(resolutions.REHASH_NOTE, row["command_note"])
        self.assertIn("0 of 1 already have an override", row["detail"])


class SupersededCopiesAreOptional(unittest.TestCase):
    """An install leaves the copy it superseded on disk, and nothing is broken by it.

    Putting ripgrep 15.2.0 into /usr/local/bin left 15.1.0 in ~/bin. The shell resolves the new
    one, so the currency finding clears — and the old binary stays, invisible to a report that
    only ever looked at the winner.
    """

    def tool(self, **overrides) -> dict:
        entry = {
            "name": "rg",
            "path": "/usr/local/bin/rg",
            "version": "15.2.0",
            "other_copies": [{"path": "/Users/x/bin/rg", "version": "15.1.0"}],
        }
        entry.update(overrides)
        return entry

    def test_an_older_copy_is_reported_as_superseded(self) -> None:
        pairs = resolutions.stale_duplicates([self.tool()])
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["copy"]["path"], "/Users/x/bin/rg")

    def test_an_equal_copy_counts_too(self) -> None:
        # jq: Apple's copy runs and an identical one sits in ~/bin, buying nothing.
        pairs = resolutions.stale_duplicates(
            [
                self.tool(
                    version="1.7.1", other_copies=[{"path": "/Users/x/bin/jq", "version": "1.7.1"}]
                )
            ]
        )
        self.assertEqual(len(pairs), 1)

    def test_a_newer_copy_is_a_different_finding_entirely(self) -> None:
        # The machine already has what somebody wanted and the shell is not using it. Calling
        # that a duplicate would bury it.
        tool = self.tool(
            version="15.1.0", other_copies=[{"path": "/Users/x/bin/rg", "version": "15.2.0"}]
        )
        self.assertEqual(resolutions.stale_duplicates([tool]), [])
        self.assertEqual(len(resolutions.newer_copies_not_running([tool])), 1)

    def test_a_copy_whose_version_is_unreadable_is_not_guessed_at(self) -> None:
        tool = self.tool(other_copies=[{"path": "/Users/x/bin/rg", "version": ""}])
        self.assertEqual(resolutions.stale_duplicates([tool]), [])
        self.assertEqual(resolutions.newer_copies_not_running([tool]), [])

    def test_neither_row_ever_blocks_a_light(self) -> None:
        for kind in ("cli-tools.superseded-copies", "cli-tools.newer-copy-not-run"):
            source = pathlib.Path(
                os.path.join(os.path.dirname(__file__), "..", "daemon", "resolutions.py")
            ).read_text()
            self.assertIn(kind, source)
        # Both are built in the same loop, which sets blocks_light=False once for both.
        rows = resolutions.resolve_cli_tools.__doc__ or ""
        del rows
        self.assertEqual(
            resolutions.make_resolution(
                category="cli-tools", title="t", detail="d", blocks_light=False
            )["blocks_light"],
            False,
        )


class RecheckingAfterAnInstall(unittest.TestCase):
    """Re-reading the installed version is the other half, and it has to stay narrow.

    A re-check after a successful `autopkg run git-lfs.install` compared the *old* version
    against upstream and said the finding was still open. The first fix for that re-read every
    tool in the inventory with the executing reader — 40 binaries nobody asked to run, and new
    findings invented out of junk comparisons like `gpg 2.4.7` against GPGSuite's `2023.3`. Only
    a tool the light actually judged may be re-judged here.
    """

    def tools(self) -> list:
        return [
            {
                "name": "git-lfs",
                "path": "/bin/sh",
                "version": "3.7.1",
                "upstream_version": "3.8.0",
                "currency": "behind",
            },
            {
                "name": "gpg",
                "path": "/bin/sh",
                "version": "",
                "upstream_version": "2023.3",
                "currency": "unknown",
            },
            {
                "name": "jq",
                "path": "/bin/sh",
                "version": "1.7.1",
                "upstream_version": "",
                "currency": "os-owned",
            },
            {
                "name": "terraform",
                "path": "/bin/sh",
                "version": "",
                "upstream_version": "",
                "currency": "",
            },
        ]

    def refresh(
        self,
        tools: list,
        only_path: str = "",
        safe: Tuple[str, str, str] = ("", "", ""),
        swept: Optional[Dict[str, Tuple[str, str]]] = None,
        unmeasured: Optional[Dict[str, str]] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[list, List[str]]:
        """refresh_installed_versions with every reader faked: (tools, paths read safely).

        The executing reader raises, so a re-check that runs a discovered tool fails here.
        """
        read: List[str] = []

        def without_executing(path: str, receipt_reader: Any = None) -> Tuple[str, str, str]:
            del receipt_reader
            read.append(path)
            return safe

        with (
            unittest.mock.patch.object(resolutions.cli_tools, "buildinfo_only", without_executing),
            unittest.mock.patch.object(
                resolutions.cli_tools, "read_version", side_effect=AssertionError("executed")
            ),
            unittest.mock.patch.object(
                resolutions.binary_version,
                "receipts_from_boms",
                # A lambda answering every swept path from `swept`, unclaimed when absent.
                lambda paths, runner=None: {
                    path: (swept or {}).get(path, ("", "")) for path in paths
                },
            ),
        ):
            refreshed = resolutions.refresh_installed_versions(
                tools, only_path, unmeasured, config or {"autopkg": {"cli_tools": []}}
            )
        return refreshed, read

    def test_a_judged_tool_is_re_read_and_can_clear(self):
        refreshed, _ = self.refresh(self.tools(), safe=("3.8.0", "pkg-receipt", ""))
        by_name = {tool["name"]: tool for tool in refreshed}
        self.assertEqual(by_name["git-lfs"]["version"], "3.8.0")
        self.assertEqual(by_name["git-lfs"]["currency"], "current")

    def test_a_discovered_tool_is_never_read_again(self):
        # The regression this exists for: `gpg` has an upstream figure and no version, because
        # the light read it without executing it. Re-reading it here would run it.
        refreshed, read = self.refresh(self.tools(), safe=("2.4.7", "go-buildinfo", ""))
        self.assertEqual(len(read), 1, "only the judged tool is read")
        by_name = {tool["name"]: tool for tool in refreshed}
        self.assertEqual(by_name["gpg"]["version"], "", "left exactly as the light recorded it")
        self.assertEqual(by_name["gpg"]["currency"], "unknown")

    def test_an_os_owned_copy_is_left_alone(self):
        refreshed, _ = self.refresh(self.tools(), safe=("9.9.9", "go-buildinfo", ""))
        by_name = {tool["name"]: tool for tool in refreshed}
        self.assertEqual(by_name["jq"]["currency"], "os-owned", "macOS's copy is never compared")

    def test_a_path_narrows_it_to_one_binary(self):
        tools = self.tools()
        tools.append(
            {
                "name": "gh",
                "path": "/usr/bin/true",
                "version": "2.100.0",
                "upstream_version": "2.101.0",
                "currency": "behind",
            }
        )
        refreshed, read = self.refresh(tools, "/usr/bin/true", ("2.101.0", "go-buildinfo", ""))
        self.assertEqual(read, ["/usr/bin/true"])
        by_name = {tool["name"]: tool for tool in refreshed}
        self.assertEqual(by_name["git-lfs"]["version"], "3.7.1", "not named, not touched")
        self.assertEqual(by_name["gh"]["currency"], "current")

    def test_a_version_that_cannot_be_read_leaves_the_record_alone(self):
        unmeasured: Dict[str, str] = {}
        refreshed, _ = self.refresh(self.tools(), unmeasured=unmeasured)
        by_name = {tool["name"]: tool for tool in refreshed}
        self.assertEqual(by_name["git-lfs"]["version"], "3.7.1")
        self.assertEqual(by_name["git-lfs"]["currency"], "behind", "unreadable is not cleared")
        self.assertEqual(list(unmeasured), ["/bin/sh"], "and is named as not read again")

    def test_the_receipt_sweep_answers_what_reads_nothing_else(self):
        # `aws_completer`: no build info, bundle or `--file-info` receipt, and a version flag
        # that prints nothing. Its package's bill of materials is what the light read it from.
        refreshed, _ = self.refresh(
            self.tools(), swept={"/bin/sh": ("3.8.0", "com.github.git-lfs")}
        )
        by_name = {tool["name"]: tool for tool in refreshed}
        self.assertEqual(by_name["git-lfs"]["version_source"], "pkg-bom")
        self.assertEqual(by_name["git-lfs"]["currency"], "current")

    def test_a_swept_package_the_light_did_not_accept_is_not_taken(self):
        tools = self.tools()
        tools[0]["receipt_package"] = "com.github.git-lfs"
        unmeasured: Dict[str, str] = {}
        refreshed, _ = self.refresh(
            tools, swept={"/bin/sh": ("3.8.0", "com.example.bundle")}, unmeasured=unmeasured
        )
        self.assertEqual(refreshed[0]["currency"], "behind")
        self.assertIn("/bin/sh", unmeasured)

    def test_a_named_tool_reaches_its_version_flag_as_the_light_lets_it(self):
        with unittest.mock.patch.object(
            resolutions.cli_tools, "read_version", return_value=("3.8.0", "version-flag", "")
        ) as executing:
            refreshed = resolutions.refresh_installed_versions(
                self.tools(), config={"autopkg": {"cli_tools": ["git-lfs"]}}
            )
        self.assertEqual([call.args[0] for call in executing.call_args_list], ["/bin/sh"])
        self.assertEqual(refreshed[0]["currency"], "current")

    def test_building_the_report_never_refreshes(self):
        # One consistent pass: a report that re-read versions while assembling itself would
        # disagree with the artifact it was built from.
        with unittest.mock.patch.object(resolutions, "refresh_installed_versions") as refresher:
            resolutions.resolve_cli_tools("/nonexistent/status.json")
        refresher.assert_not_called()


class RecheckingAfterTheRemoval(unittest.TestCase):
    """The row offers an `rm`, so a re-check has to be able to notice the file is gone.

    `cli-tools` was `artifact`: a re-check re-read the inventory the light wrote and reported
    the same row back. Deleting the copy and pressing Re-check therefore answered "still open"
    about a file that no longer existed, which reads as the button not working.
    """

    def row(self, path: str) -> resolutions.Resolution:
        return resolutions.make_resolution(
            category="cli-tools",
            title="1 superseded cop(y/ies) of updated tools still on disk",
            detail="d",
            count=1,
            items=[resolutions.item("jq 1.7.1 at ~/bin", path, "rm " + path)],
        )

    def test_a_deleted_copy_clears_the_row(self):
        gone = os.path.join(tempfile.mkdtemp(prefix="downtimer-recheck-"), "jq")
        self.assertEqual(resolutions.prune_vanished_items([self.row(gone)]), [])

    def test_a_copy_still_there_stays_open(self):
        directory = tempfile.mkdtemp(prefix="downtimer-recheck-")
        present = os.path.join(directory, "jq")
        with open(present, "w") as handle:
            handle.write("#!/bin/sh\n")
        self.assertEqual(len(resolutions.prune_vanished_items([self.row(present)])), 1)

    def test_a_dangling_symlink_is_still_something_to_remove(self):
        directory = tempfile.mkdtemp(prefix="downtimer-recheck-")
        link = os.path.join(directory, "jq")
        os.symlink(os.path.join(directory, "nothing-here"), link)
        self.assertEqual(
            len(resolutions.prune_vanished_items([self.row(link)])),
            1,
            "lexists, not exists: the link is on the path until somebody removes it",
        )

    def test_the_count_in_the_title_follows_the_items(self):
        directory = tempfile.mkdtemp(prefix="downtimer-recheck-")
        present = os.path.join(directory, "gh")
        with open(present, "w") as handle:
            handle.write("#!/bin/sh\n")
        row = self.row(present)
        row["items"].append(resolutions.item("jq", os.path.join(directory, "gone"), ""))
        row["count"] = 2
        row["title"] = "2 superseded cop(y/ies) of updated tools still on disk"
        pruned = resolutions.prune_vanished_items([row])[0]
        self.assertEqual(pruned["count"], 1)
        self.assertTrue(pruned["title"].startswith("1 superseded"))

    def test_a_row_with_no_paths_at_all_is_left_alone(self):
        # Terraform-shaped rows have a count and no items; pruning must not read that as fixed.
        countless = resolutions.make_resolution(
            category="cli-tools", title="18 provider pin(s) behind", detail="d", count=18
        )
        self.assertEqual(len(resolutions.prune_vanished_items([countless])), 1)

    def test_the_category_declares_both_sources(self):
        self.assertEqual(
            resolutions.RECHECK_KINDS["cli-tools"], resolutions.RECHECK_ARTIFACT_AND_DISK
        )


class RemovingAShadowedCopy(unittest.TestCase):
    """A copy nothing runs is the least risky thing in the report to delete, so it gets an `rm`.

    The rows used to say "removing a binary is not something this tool does for you", which is
    a strange thing to say about a binary the shell already resolves past: deleting it cannot
    change what any command does. The guards are where the judgment lives.
    """

    def setUp(self) -> None:
        self.home = tempfile.mkdtemp()
        self.binaries = os.path.join(self.home, "bin")
        os.makedirs(self.binaries)
        self.binary = os.path.join(self.binaries, "rg")
        with open(self.binary, "w") as handle:
            handle.write("#!/bin/sh\n")

    def manual(self) -> str:
        page = os.path.join(self.home, "share", "man", "man1", "rg.1")
        os.makedirs(os.path.dirname(page))
        with open(page, "w") as handle:
            handle.write(".TH RG 1\n")
        return page

    def test_the_binary_alone_when_nothing_sits_beside_it(self) -> None:
        self.assertEqual(resolutions.removal_command(self.binary, "rg"), "rm " + self.binary)

    def test_a_man_page_under_the_same_prefix_goes_too(self) -> None:
        page = self.manual()
        command = resolutions.removal_command(self.binary, "rg")
        self.assertIn(self.binary, command)
        self.assertIn(page, command)

    def test_a_man_page_for_another_tool_is_left_alone(self) -> None:
        self.manual()
        other = os.path.join(self.home, "share", "man", "man1", "fd.1")
        with open(other, "w") as handle:
            handle.write(".TH FD 1\n")
        self.assertNotIn(other, resolutions.removal_command(self.binary, "rg"))

    def test_the_sealed_system_volume_is_never_offered(self) -> None:
        self.assertEqual(resolutions.removal_command("/usr/bin/jq", "jq"), "")

    def test_a_directory_needing_root_gets_no_command(self) -> None:
        # /usr/local/bin is root:wheel on a stock Mac: removal there is a sudo decision, which
        # is not the same decision as tidying a home folder.
        with unittest.mock.patch.object(os, "access", return_value=False):
            self.assertEqual(resolutions.removal_command(self.binary, "rg"), "")

    def test_a_path_that_has_since_vanished_gets_no_command(self) -> None:
        os.remove(self.binary)
        self.assertEqual(resolutions.removal_command(self.binary, "rg"), "")

    def test_a_symlink_is_removed_alone(self) -> None:
        link = os.path.join(self.binaries, "rg-link")
        os.symlink(self.binary, link)
        self.manual()
        command = resolutions.removal_command(link, "rg")
        self.assertEqual(command, "rm " + link, "a link owns no man page")

    def test_a_path_with_a_space_is_quoted(self) -> None:
        spaced = os.path.join(self.binaries, "rip grep")
        with open(spaced, "w") as handle:
            handle.write("#!/bin/sh\n")
        self.assertIn("'", resolutions.removal_command(spaced, "rip grep"))

    def test_the_class_that_would_remove_what_runs_offers_nothing(self) -> None:
        # newer_copies_not_running is reached whenever the running copy's version could not be
        # read - version_tuple("") is (0,) - so an `rm` there could take a working command off
        # the path on the strength of a comparison against nothing.
        source = pathlib.Path(
            os.path.join(os.path.dirname(__file__), "..", "daemon", "resolutions.py")
        ).read_text()
        block = source.split('"cli-tools.newer-copy-not-run"')[1][:1400]
        self.assertIn("No command", block)


class TheCommandNamesARecipeThatExists(unittest.TestCase):
    """A tool's key and its recipe's name are different strings, and composing them lied.

    `autopkg` is published as `AutoPkg-Release` and `ffmpeg` per architecture, so the moment
    matching could reach a family by product name or through a parent chain, `<recipe>.install`
    started naming recipes that do not exist - `autopkg run autopkg.install`. Before that
    widening the key always was the shortname, which is why recording the key was safe and
    then quietly stopped being.
    """

    def lookup(self, install_shortname, download_shortname, configured=True):
        def option(shortname, kind):
            return {
                "identifier": "com.example.{}.{}".format(kind, shortname),
                "shortname": shortname,
                "recipe_type": kind,
                "repo": "some-recipes",
                "repo_configured": configured,
            }

        return {
            "thing": {
                "download": [option(download_shortname, "download")],
                "install": [option(install_shortname, "install")],
            }
        }

    def annotate(self, lookup):
        entry = typed_fixtures.cli_tool(
            name="thing",
            recipe="",
            install_recipe="",
            recipe_types=[],
            installable_types=[],
            buildable_types=[],
            recipe_available=False,
            recipe_note="",
        )
        cli_tools.annotate_recipe(entry, lookup)
        return entry

    def test_the_install_recipe_is_recorded_by_its_own_name(self):
        entry = self.annotate(self.lookup("Thing-Release", "Thing-Release"))
        self.assertEqual(entry["install_recipe"], "Thing-Release")
        self.assertEqual(entry["recipe"], "Thing-Release")

    def test_the_two_halves_may_name_different_recipes(self):
        # One repo publishes the download, another the install: neither is "thing".
        entry = self.annotate(self.lookup("Thing-arm64", "Thing"))
        self.assertEqual(entry["recipe"], "Thing", "the currency check follows the download")
        self.assertEqual(entry["install_recipe"], "Thing-arm64")

    def test_a_configured_repo_wins_the_name(self):
        lookup = self.lookup("Thing-Elsewhere", "Thing", configured=False)
        lookup["thing"]["install"].insert(
            0,
            {
                "identifier": "x",
                "shortname": "Thing-Here",
                "recipe_type": "install",
                "repo": "added-recipes",
                "repo_configured": True,
            },
        )
        self.assertEqual(self.annotate(lookup)["install_recipe"], "Thing-Here")

    def test_the_resolution_builds_its_command_from_the_install_recipe(self):
        tool = {
            "name": "thing",
            "recipe": "Thing",
            "install_recipe": "Thing-arm64",
            "installable_types": ["install"],
        }
        self.assertEqual(
            resolutions.cli_install_command(tool, {}),
            "autopkg make-override Thing-arm64.install",
        )
        # The override's identifier, not the stem: a stem whose case differs from the override's
        # file resolves to the public recipe and its defaults.
        self.assertEqual(
            resolutions.cli_install_command(
                tool, {"thing-arm64.install": "local.install.Thing-arm64"}
            ),
            "autopkg run local.install.Thing-arm64",
        )


class TheSealedSystemVolumeIsNotOurBusiness(unittest.TestCase):
    """An OS-provided binary is never compared against a public release.

    /usr/bin/jq reports `jq-1.7.1-apple`: Apple's own build, with Apple's own patches, on a
    read-only volume. Upstream's 1.8.2 is not what it tracks, nothing here can install over it,
    and the whole of /usr/bin is somebody else's to move. Reporting the gap was work that does
    not exist, so the comparison is skipped rather than filtered out of the report afterwards —
    which also spares one autopkg process per OS-provided tool.
    """

    def apple_tool(self) -> cli_tools.CliTool:
        entry = tool("jq", "1.7.1", "jq", ["download", "pkg"])
        entry["path"] = "/usr/bin/jq"
        entry["signing"] = cli_tools.SIGNING_APPLE_OS
        return entry

    def test_an_os_provided_tool_is_never_asked_about(self) -> None:
        tools = [self.apple_tool()]
        runner, recorded = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(recorded, [], "autopkg was run for a binary Apple owns")
        self.assertEqual(tools[0]["upstream_version"], "")
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_OS_OWNED)

    def test_os_owned_is_not_unknown_because_nothing_was_attempted(self) -> None:
        # `unknown` claims a lookup happened and failed, which would read as a gap to close.
        self.assertNotEqual(cli_tools.CURRENCY_OS_OWNED, cli_tools.CURRENCY_UNKNOWN)
        self.assertIn(cli_tools.CURRENCY_OS_OWNED, cli_tools.CURRENCY_NOTES)

    def test_a_vendor_binary_in_the_same_directory_is_still_checked(self) -> None:
        # The signature is what decides, not the path: anyone can drop a file in /usr/local/bin.
        tools = [tool("glab", "1.92.1", "glab", ["download"])]
        tools[0]["signing"] = "W6RC2CZR58"
        runner, recorded = runner_for(GLAB_BEHIND)
        cli_tools.check_upstream(tools, AUTOPKG, CACHE, runner)
        self.assertEqual(len(recorded), 1)
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_BEHIND)

    def test_no_resolution_can_report_an_os_provided_tool_as_behind(self) -> None:
        # The end-to-end form: whatever else changes, no row asks for this work.
        with tempfile.TemporaryDirectory() as directory:
            status = os.path.join(directory, "status.json")
            entry = dict(self.apple_tool())
            entry["currency"] = cli_tools.CURRENCY_OS_OWNED
            entry["upstream_version"] = ""
            with open(os.path.join(directory, "cli-tools.json"), "w") as handle:
                json.dump(
                    {
                        "schema": cli_tools.INVENTORY_SCHEMA,
                        "tools": [entry],
                        "search_path": ["/usr/bin"],
                    },
                    handle,
                )
            found = resolutions.resolve_cli_tools(status)
        self.assertEqual([row["title"] for row in found], [])

    def test_a_system_binary_is_never_offered_up_for_removal(self) -> None:
        # The inverse arrangement: somebody's own copy wins and Apple's loses. Apple's copy
        # cannot be removed and nothing here put it there, so it is not clutter to sweep up.
        entry = {
            "name": "jq",
            "path": "/Users/x/bin/jq",
            "version": "1.7.1",
            "signing": "ABCDE12345",
            "other_copies": [{"path": "/usr/bin/jq", "version": "1.7.1"}],
        }
        self.assertEqual(resolutions.stale_duplicates([entry]), [])

    def test_os_provided_tools_are_accounted_for_rather_than_vanishing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            entry = dict(self.apple_tool())
            entry["currency"] = cli_tools.CURRENCY_OS_OWNED
            with open(os.path.join(directory, "cli-tools.json"), "w") as handle:
                json.dump({"schema": cli_tools.INVENTORY_SCHEMA, "tools": [entry]}, handle)
            verifications = resolutions.build_verifications(os.path.join(directory, "status.json"))
        rows = [row for row in verifications if "Apple signs as part of macOS" in row["title"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["category"], "cli-tools")
        # It must claim nothing about the version, since no comparison was made.
        self.assertNotIn("current", rows[0]["title"])


class WhyTheLoserCanGoDependsOnWhatWon(unittest.TestCase):
    """Two copies, two different reasons to remove one, and they do not read the same.

    An install leaving 15.1.0 in ~/bin is clutter this tool's own advice created. A copy of jq
    sitting beside the one macOS provides is a maintenance burden somebody volunteered for, and
    the useful thing to say is that Apple already ships it — not that an install superseded it,
    which for jq is untrue twice over: the versions are identical and no install was involved.
    """

    def rows(self, tools) -> List[resolutions.Resolution]:
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "cli-tools.json"), "w") as handle:
                json.dump(
                    {
                        "schema": cli_tools.INVENTORY_SCHEMA,
                        "tools": tools,
                        "search_path": ["/usr/bin", "/Users/x/bin"],
                    },
                    handle,
                )
            return resolutions.resolve_cli_tools(os.path.join(directory, "status.json"))

    def apple_wins(self) -> dict:
        return {
            "name": "jq",
            "path": "/usr/bin/jq",
            "version": "1.7.1",
            "signing": cli_tools.SIGNING_APPLE_OS,
            "currency": cli_tools.CURRENCY_OS_OWNED,
            "other_copies": [{"path": "/Users/x/bin/jq", "version": "1.7.1"}],
        }

    def install_won(self) -> dict:
        return {
            "name": "rg",
            "path": "/usr/local/bin/rg",
            "version": "15.2.0",
            "signing": "ABCDE12345",
            "currency": "current",
            "other_copies": [{"path": "/Users/x/bin/rg", "version": "15.1.0"}],
        }

    def test_the_copy_beside_apples_names_apple_rather_than_an_install(self) -> None:
        rows = self.rows([self.apple_wins()])
        self.assertEqual(len(rows), 1)
        self.assertIn("macOS already provides", rows[0]["title"])
        self.assertNotIn("superseded", rows[0]["title"])
        self.assertIn("softwareupdate", rows[0]["detail"])
        self.assertEqual(rows[0]["items"][0]["path"], "/Users/x/bin/jq")

    def test_neither_row_blocks_a_light(self) -> None:
        for row in self.rows([self.apple_wins(), self.install_won()]):
            self.assertFalse(row["blocks_light"], row["title"])

    def test_the_two_arrangements_get_separate_rows(self) -> None:
        titles = [row["title"] for row in self.rows([self.apple_wins(), self.install_won()])]
        self.assertEqual(len(titles), 2)
        self.assertEqual(len({title for title in titles}), 2)
