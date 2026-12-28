"""GitHub's rate limit is not a failure, and one light runs once at a time.

Measured on 2026-10-27: light 3 failed at 02:06Z, 05:31Z and 05:35Z and passed at 02:43Z and
07:19Z. In every failing run two recipes failed each attempt with the line below, the retry sets
spent 194s and 276s asking again inside GitHub's hour, and the errored checks failed the light
with no category - a failing square and an empty window, meaning *wait*. Two of those runs
overlapped, which doubled the requests against a limit both were already over.

Every autopkg answer here is scripted per argv; nothing reaches the network or the host.
"""

import contextlib
import fcntl
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from typing import Any, Callable, ContextManager, Dict, List, Optional, Tuple, cast

import app_provenance
import app_usage
import artifacts
import checks_autopkg
import cli_tools
import dependencies
import downtimer
import dtcommon
import dtconfig
import jetbrains_toolbox
import munki_managed
import osquery_client
import progress
import recipe_index
import resolution_model
import resolutions
from test_executable_absence import managed_index, provenance_index, usage_index
from test_light_promise import disagreements

# What autopkg printed on 2026-10-27, verbatim from ~/Library/Logs/Downtimer/thirdparty.log.
MEASURED_403 = (
    "Error in local.install.MunkiAdmin: Processor: GitHubReleasesInfoProvider: Error: "
    "Unexpected GitHub API status code 403."
)


def recorded_pause(pauses: List[float]) -> Callable[[float], bool]:
    """A stand-in for `child_usage.pause_unless_stopping` that records each pause and never
    reports a stop."""

    def pause(seconds: float) -> bool:
        pauses.append(seconds)
        return False

    return pause


RETRYING_POLICY = {
    "attempts_per_set": 3,
    "sets": 2,
    "initial_backoff_seconds": 2.0,
    "backoff_multiplier": 2.0,
    "pause_between_sets_seconds": 120.0,
}


class RecognizingARefusal(unittest.TestCase):
    """The matching rule, checked against what autopkg prints and to what it must not swallow."""

    def test_the_measured_line_is_a_refusal(self) -> None:
        self.assertEqual(cli_tools.github_refusal(MEASURED_403), MEASURED_403)
        self.assertTrue(checks_autopkg.refused_by_github(MEASURED_403))

    def test_a_429_and_githubs_own_wording_are_refusals(self) -> None:
        for line in (
            "Processor: GitHubReleasesInfoProvider: Error: Unexpected GitHub API status code 429.",
            "GitHub: API rate limit exceeded for 203.0.113.9.",
            "You have exceeded a secondary rate limit; see docs.github.com/rest",
        ):
            self.assertTrue(checks_autopkg.refused_by_github(line), line)

    def test_the_refusal_is_found_on_its_own_line_of_longer_output(self) -> None:
        output = "Processing local.install.Secretive...\n" + MEASURED_403 + "\nFailed.\n"
        self.assertEqual(cli_tools.github_refusal(output), MEASURED_403)

    def test_a_vendors_403_or_another_github_status_stays_an_error(self) -> None:
        # Conservative on purpose: only a line naming GitHub, with a limit's status or wording.
        for line in (
            "Processor: URLDownloader: Error: curl: (22) The requested URL returned error: 403",
            "Error: Unexpected GitHub API status code 404.",
            "Error: Unexpected GitHub API status code 4030.",
            "Error in local.install.Thing: server says status code 403",
            "No releases found for repo 'sveinbjornt/Platypus' on page 1",
        ):
            self.assertFalse(checks_autopkg.refused_by_github(line), line)


def ready_entry(app: str, identifier: str, version: str) -> checks_autopkg.MapEntry:
    """A still-used app with an `.install` override, which is what light 3 checks."""
    entry: checks_autopkg.MapEntry = {
        "app": app,
        # Nowhere on any Mac: the check reads the installed bundle, and a test may not read the
        # host's. Unreadable, it falls back to `installed_version`, as the light does.
        "path": "/nonexistent/Applications/{}.app".format(app),
        "bundle_id": "com.example." + app,
        "installed_version": version,
        "state": checks_autopkg.STATE_READY,
        "recipe": app + ".install",
        "recipe_identifier": "com.github.autopkg.install." + app,
        "recipe_note": "",
        "install_target": recipe_index.INSTALL_TARGET_VERIFIED,
        "install_target_note": "",
        "repo": "",
        "repo_configured": True,
        "available_types": ["install"],
        "confidence": "exact",
        "approved": True,
        "override_path": "",
        "override_identifier": identifier,
        "trusted": True,
        "download_repo": "",
        "download_recipe": "",
        "usage": app_usage.VERDICT_IN_USE,
        "days_idle": 1,
        "days_until_unused": None,
        "architectures": [],
    }
    return entry


class ScriptedAutopkg:
    """`dtcommon.run` for `autopkg run --check`: a report per target, every call counted.

    `answers` maps a target to the failure message its report has, or "" for a clean
    report with nothing downloaded. A target it does not name raises, so a check nobody
    scripted cannot pass by accident.
    """

    def __init__(self, answers: Dict[str, str]) -> None:
        self.answers = answers
        self.calls: List[str] = []

    def __call__(self, argv: List[str], timeout: int = 0, **_: Any) -> Tuple[int, str, str]:
        target = argv[argv.index("--check") + 1]
        if target not in self.answers:
            raise AssertionError("unscripted autopkg run: {}".format(argv))
        self.calls.append(target)
        report_path = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--report-"))
        message = self.answers[target]
        failures = [{"message": message, "recipe": target}] if message else []
        with open(report_path, "wb") as handle:
            plistlib.dump({"failures": failures, "summary_results": {}}, handle)
        return (1 if message else 0), "", ""


class RefusedChecks(unittest.TestCase):
    """One recipe's check, end to end through the retry loop, with autopkg scripted."""

    ENTRY = ready_entry("MunkiAdmin", "local.install.MunkiAdmin", "1.9")

    def verdict(
        self, message: str, target: str = "local.install.MunkiAdmin"
    ) -> Tuple[Tuple[str, str], ScriptedAutopkg, List[float]]:
        entry = dict(self.ENTRY, override_identifier=target)
        autopkg = ScriptedAutopkg({target: message})
        sleeps: List[float] = []
        cache = tempfile.mkdtemp(prefix="downtimer-rate-cache-")
        self.addCleanup(shutil.rmtree, cache)
        with (
            unittest.mock.patch.object(dtcommon, "run", autopkg),
            # Each pause's length recorded, answering "not stopping".
            unittest.mock.patch.object(
                dtcommon.child_usage, "pause_unless_stopping", recorded_pause(sleeps)
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            answer = checks_autopkg.check_one_recipe(
                cast(checks_autopkg.MapEntry, entry),
                "/nonexistent/autopkg",
                [],
                RETRYING_POLICY,
                cache,
            )
        return answer[:2], autopkg, sleeps

    def test_the_measured_403_is_rate_limited_and_asked_once(self) -> None:
        (verdict, note), autopkg, sleeps = self.verdict(MEASURED_403)
        self.assertEqual(verdict, "rate-limited")
        self.assertEqual(note, MEASURED_403)
        self.assertEqual(autopkg.calls, ["local.install.MunkiAdmin"], "a refusal is not retried")
        self.assertEqual(sleeps, [], "no backoff and no pause between sets")

    def test_a_genuine_error_still_spends_every_retry(self) -> None:
        # The control: the same policy against an ordinary failure retries six times, so the
        # test above is measuring the refusal and not a policy that never retries.
        (verdict, note), autopkg, sleeps = self.verdict(
            "Error in local.install.MunkiAdmin: Processor: URLTextSearcher: Error: No match"
        )
        self.assertEqual(verdict, "error")
        self.assertEqual(len(autopkg.calls), 6)
        self.assertEqual(len(sleeps), 5, "four backoffs and one pause between the two sets")
        self.assertIn(dtcommon.RESIGNATION_LAST_ERROR + "Error in local.install", note)

    def test_a_long_identifier_cannot_clip_the_refusal_away(self) -> None:
        # The identifier leads autopkg's line; at 160 characters the status code fell off.
        target = "local.install." + "VeryLongOverrideName" * 8
        message = MEASURED_403.replace("local.install.MunkiAdmin", target)
        self.assertGreater(message.index("403"), checks_autopkg.FAILURE_CLIP)
        (verdict, _), autopkg, _ = self.verdict(message, target)
        self.assertEqual(verdict, "rate-limited")
        self.assertEqual(len(autopkg.calls), 1)


class SettlingARefusedCheck(unittest.TestCase):
    """What a refused check records, against every earlier answer it can find."""

    READY = [ready_entry("MunkiAdmin", "local.install.MunkiAdmin", "1.9")]
    REFUSED = [("local.install.MunkiAdmin", "rate-limited", MEASURED_403)]

    def settle(self, previous: List[Dict[str, Any]], stamp: str = "") -> Dict[str, Any]:
        records = checks_autopkg.settle_recipe_checks(self.READY, self.REFUSED, previous, stamp)
        self.assertEqual(len(records), 1)
        return dict(records[0])

    def earlier(self, verdict: str, **overrides: Any) -> Dict[str, Any]:
        record = {
            "app": "MunkiAdmin",
            "target": "local.install.MunkiAdmin",
            "installed_version": "1.9",
            "verdict": verdict,
            "note": "",
            "measured_utc": "2026-10-27T02:43:09Z",
        }
        record.update(overrides)
        return record

    def test_a_current_answer_is_kept_and_dated(self) -> None:
        record = self.settle([self.earlier("current")])
        self.assertEqual(record["verdict"], "current")
        self.assertTrue(record["rate_limited"])
        self.assertEqual(record["carried_from_utc"], "2026-10-27T02:43:09Z")
        self.assertEqual(record["measured_utc"], "2026-10-27T02:43:09Z")
        self.assertEqual(record["refusal"], MEASURED_403)

    def test_an_update_keeps_its_download_as_its_note(self) -> None:
        # The update row reads the note as the cached download's path.
        record = self.settle([self.earlier("update-available", note="/cache/MunkiAdmin.dmg")])
        self.assertEqual(record["verdict"], "update-available")
        self.assertEqual(record["note"], "/cache/MunkiAdmin.dmg")
        self.assertEqual(record["carried_from_utc"], "2026-10-27T02:43:09Z")

    def test_no_earlier_answer_is_unknown_never_current(self) -> None:
        record = self.settle([])
        self.assertEqual(record["verdict"], "unknown")
        self.assertEqual(record["measured_utc"], "")
        self.assertEqual(record["carried_from_utc"], "")
        self.assertEqual(record["note"], "GitHub rate limit; no earlier answer to keep")

    def test_an_earlier_check_with_no_verdict_has_nothing_to_keep(self) -> None:
        for verdict in ("seeded", "error", "unknown"):
            self.assertEqual(self.settle([self.earlier(verdict)])["verdict"], "unknown", verdict)

    def test_an_answer_about_an_older_install_is_not_kept(self) -> None:
        record = self.settle([self.earlier("current", installed_version="1.8")])
        self.assertEqual(record["verdict"], "unknown")
        self.assertIn("for 1.8, not 1.9", record["note"])

    def test_a_kept_answer_keeps_its_first_date_through_another_refusal(self) -> None:
        once = self.settle([self.earlier("current")])
        twice = self.settle([once])
        self.assertEqual(twice["carried_from_utc"], "2026-10-27T02:43:09Z")

    def test_a_record_from_before_records_were_dated_takes_its_files_date(self) -> None:
        earlier = self.earlier("current")
        del earlier["measured_utc"]
        record = self.settle([earlier], stamp="2026-10-26T23:00:00Z")
        self.assertEqual(record["carried_from_utc"], "2026-10-26T23:00:00Z")

    def test_a_checked_recipe_is_never_marked_refused(self) -> None:
        records = checks_autopkg.settle_recipe_checks(
            self.READY, [("local.install.MunkiAdmin", "current", "")], [], ""
        )
        self.assertFalse(records[0]["rate_limited"])
        self.assertEqual(records[0]["carried_from_utc"], "")
        self.assertTrue(records[0]["measured_utc"])


class LightThree(unittest.TestCase):
    """The light over two ready recipes, every read of the Mac answered by a fixture."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-rate-light-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.entries = [
            ready_entry("MunkiAdmin", "local.install.MunkiAdmin", "1.9"),
            ready_entry("Secretive", "local.install.Secretive", "2.4"),
        ]

    def earlier(self, records: List[Dict[str, Any]]) -> None:
        error = artifacts.publish(
            os.path.join(self.support, checks_autopkg.RECIPE_CHECKS_FILENAME),
            checks_autopkg.RECIPE_CHECKS_SCHEMA,
            {"checks": records, "generated_utc": "2026-10-27T02:43:09Z"},
        )
        self.assertEqual(error, "")

    def run_light(self, answers: Dict[str, str]) -> Tuple[Dict[str, Any], ScriptedAutopkg]:
        autopkg = ScriptedAutopkg(answers)
        config: Dict[str, Any] = {
            "status_path": self.status_path,
            "retry": RETRYING_POLICY,
            "autopkg": {
                "scope_check": False,
                "recipe_map_path": "",
                "cache_dir": os.path.join(self.root, "cache"),
            },
        }
        patches: List[ContextManager[Any]] = [
            unittest.mock.patch.object(dependencies, "verify_for_light", return_value=([], [])),
            unittest.mock.patch.object(
                resolution_model, "reachable_override_dirs", return_value=([], [])
            ),
            unittest.mock.patch.object(
                recipe_index, "load_index", return_value=({}, "fixture", None)
            ),
            unittest.mock.patch.object(checks_autopkg, "configured_repos", return_value=[]),
            # Not the developer's ~/Library/AutoPkg/Cache, where an override of the same
            # identifier may have a run that answers a fixture's offered version.
            unittest.mock.patch.object(
                resolutions,
                "operator_autopkg_cache",
                lambda: os.path.join(self.root, "operator-cache"),
            ),
            unittest.mock.patch.object(recipe_index, "build_lookup", return_value={}),
            unittest.mock.patch.object(checks_autopkg, "scan_installed_apps", return_value={}),
            unittest.mock.patch.object(
                checks_autopkg.pkg_receipts,
                "read_receipts",
                return_value=([], "fixture receipts", ""),
            ),
            unittest.mock.patch.object(
                checks_autopkg, "open_shared_session", return_value=(None, "", "fixture session")
            ),
            unittest.mock.patch.object(app_usage, "load_usage", return_value=usage_index()),
            unittest.mock.patch.object(munki_managed, "load_managed", return_value=managed_index()),
            unittest.mock.patch.object(osquery_client, "close_session"),
            unittest.mock.patch.object(
                app_provenance, "load_provenance", return_value=provenance_index([])
            ),
            unittest.mock.patch.object(
                checks_autopkg, "survey_cli_tools", return_value=([], [], 0.0)
            ),
            unittest.mock.patch.object(cli_tools, "publish"),
            unittest.mock.patch.object(resolution_model, "index_override_stems", return_value={}),
            unittest.mock.patch.object(
                checks_autopkg, "refresh_map_entries", return_value=self.entries
            ),
            unittest.mock.patch.object(
                jetbrains_toolbox,
                "load_state",
                return_value=jetbrains_toolbox.load_state(os.path.join(self.root, "no-toolbox")),
            ),
            unittest.mock.patch.object(dtcommon, "run", autopkg),
            # Any backoff at all would be a retry; failing loudly beats a slow suite. A lambda
            # answering "not stopping" at once.
            unittest.mock.patch.object(
                dtcommon.child_usage, "pause_unless_stopping", lambda seconds: False
            ),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            # Kept, so a test can read the stage lines the light logged.
            self.output = io.StringIO()
            stack.enter_context(contextlib.redirect_stdout(self.output))
            stack.enter_context(
                unittest.mock.patch.dict(os.environ, {dtcommon.LOG_SUBSYSTEM_ENV: ""})
            )
            light = dict(checks_autopkg.check_autopkg(config, bootstrap=False))
        return light, autopkg

    def published(self) -> Dict[str, Dict[str, Any]]:
        with open(os.path.join(self.support, checks_autopkg.RECIPE_CHECKS_FILENAME)) as handle:
            return {check["app"]: check for check in json.load(handle)["checks"]}

    def rows(self) -> List[Dict[str, Any]]:
        return [
            dict(row)
            for row in resolutions.resolve_autopkg_updates(
                self.status_path, operator_cache=os.path.join(self.root, "operator-cache")
            )
            + resolutions.resolve_recipe_checks(self.status_path)
        ]

    def test_the_recipe_checks_line_names_the_slowest_recipes_with_their_seconds(self) -> None:
        # The seconds are replaced after the real checks ran, so the ranking is the fixture's and
        # not whichever scripted check the scheduler happened to finish last.
        real_run_checks = checks_autopkg.run_checks

        def measured(*arguments: Any, **keywords: Any) -> Any:
            outcomes, figures, _, costs = real_run_checks(*arguments, **keywords)
            seconds = {"local.install.MunkiAdmin": 12.0, "local.install.Secretive": 236.0}
            return outcomes, figures, seconds, costs

        with unittest.mock.patch.object(checks_autopkg, "run_checks", measured):
            self.run_light({"local.install.MunkiAdmin": "", "local.install.Secretive": ""})
        logged = self.output.getvalue()
        lines = [line for line in logged.splitlines() if "autopkg: recipe checks:" in line]
        self.assertEqual(len(lines), 1, logged)
        self.assertIn(
            "(2 ready recipes; slowest local.install.Secretive 236.0s, "
            "local.install.MunkiAdmin 12.0s; 0 of 2 downloaded, 0 bytes; mount lock not asked)",
            lines[0],
        )

    def test_refusals_alone_do_not_fail_the_light(self) -> None:
        self.earlier(
            [
                {
                    "app": "MunkiAdmin",
                    "target": "local.install.MunkiAdmin",
                    "installed_version": "1.9",
                    "verdict": "current",
                    "note": "",
                }
            ]
        )
        light, autopkg = self.run_light(
            {
                "local.install.MunkiAdmin": MEASURED_403,
                "local.install.Secretive": MEASURED_403.replace("MunkiAdmin", "Secretive"),
            }
        )
        self.assertTrue(light["passed"], light["summary"])
        self.assertEqual(light["failures"], [])
        self.assertEqual(
            light["summary"],
            "2 apps ready: 0 current, 1 current as last measured, 1 unknown; "
            "GitHub's rate limit refused 2 checks",
        )
        self.assertEqual(
            sorted(autopkg.calls), ["local.install.MunkiAdmin", "local.install.Secretive"]
        )
        published = self.published()
        self.assertEqual(published["MunkiAdmin"]["verdict"], "current")
        self.assertEqual(published["MunkiAdmin"]["carried_from_utc"], "2026-10-27T02:43:09Z")
        self.assertEqual(published["Secretive"]["verdict"], "unknown")
        rows = self.rows()
        self.assertEqual([row["blocks_light"] for row in rows], [False])
        self.assertEqual(disagreements([light], rows), [])

    def test_the_refusal_row_names_each_recipe_and_when_its_answer_was_measured(self) -> None:
        self.earlier(
            [
                {
                    "app": "MunkiAdmin",
                    "target": "local.install.MunkiAdmin",
                    "installed_version": "1.9",
                    "verdict": "current",
                    "note": "",
                    "measured_utc": "2026-10-27T02:43:09Z",
                }
            ]
        )
        self.run_light(
            {
                "local.install.MunkiAdmin": MEASURED_403,
                "local.install.Secretive": MEASURED_403.replace("MunkiAdmin", "Secretive"),
            }
        )
        (row,) = resolutions.resolve_recipe_checks(self.status_path)
        self.assertEqual(row["category"], "autopkg-checks")
        self.assertEqual(
            row["title"],
            "2 recipe checks refused by GitHub's rate limit, keeping the last answer",
        )
        self.assertEqual(
            [entry["name"] for entry in row["items"]],
            [
                "MunkiAdmin 1.9: current, measured 2026-10-27T02:43:09Z",
                "Secretive 2.4: unknown (GitHub rate limit; no earlier answer to keep)",
            ],
        )
        self.assertEqual(row["command"], "", "nothing to run")
        self.assertEqual([entry["command"] for entry in row["items"]], ["", ""])
        for named in ("`GITHUB_TOKEN`", "`~/.autopkg_gh_token`", "resets within the hour"):
            self.assertIn(named, row["command_note"])
        self.assertNotIn("defaults write", row["command_note"], "no command writes a token")

    def test_a_kept_update_still_fails_the_light_with_its_row(self) -> None:
        # It was measured: a refusal changes how old the answer is, not what it says.
        self.earlier(
            [
                {
                    "app": "MunkiAdmin",
                    "target": "local.install.MunkiAdmin",
                    "installed_version": "1.9",
                    "verdict": "update-available",
                    "note": "installed 1.9; the recipe offers 2.0 (recipe)",
                    "offered_version": "2.0",
                    "offered_source": "recipe",
                    "offered_path": "/cache/MunkiAdmin-2.0.dmg",
                    "measured_utc": "2026-10-27T02:43:09Z",
                }
            ]
        )
        light, _ = self.run_light(
            {
                "local.install.MunkiAdmin": MEASURED_403,
                "local.install.Secretive": "",
            }
        )
        self.assertFalse(light["passed"])
        self.assertEqual(
            [
                (failure["reason"], failure["category"], failure["text"])
                for failure in light["failures"]
            ],
            [
                (
                    "updates_available",
                    "autopkg-updates",
                    "1 update available (1 as last measured)",
                )
            ],
        )
        rows = self.rows()
        update = next(row for row in rows if row["category"] == "autopkg-updates")
        self.assertTrue(update["blocks_light"])
        self.assertEqual(update["items"][0]["path"], "/cache/MunkiAdmin-2.0.dmg")
        self.assertIn("as measured 2026-10-27T02:43:09Z", update["items"][0]["name"])
        self.assertEqual(disagreements([light], rows), [])

    def test_a_genuine_error_has_its_own_reason_and_row(self) -> None:
        failure = "Error in local.install.Secretive: Processor: URLTextSearcher: Error: No match"
        light, autopkg = self.run_light(
            {
                "local.install.MunkiAdmin": MEASURED_403,
                "local.install.Secretive": failure,
            }
        )
        self.assertFalse(light["passed"])
        self.assertEqual(
            [
                (reason["reason"], reason["category"], reason["count"])
                for reason in light["failures"]
            ],
            [("check_errors", "autopkg-checks", 1)],
        )
        self.assertEqual(autopkg.calls.count("local.install.Secretive"), 6)
        self.assertEqual(autopkg.calls.count("local.install.MunkiAdmin"), 1)
        rows = self.rows()
        failed = next(row for row in rows if row["blocks_light"])
        self.assertEqual(failed["category"], "autopkg-checks")
        self.assertEqual(failed["title"], "1 recipe check failed")
        (entry,) = failed["items"]
        self.assertEqual(entry["name"], "Secretive: " + failure)
        cache = os.path.join(self.root, "cache")
        self.assertEqual(
            entry["command"],
            "autopkg run -vv --check local.install.Secretive -k CACHE_DIR=" + cache,
        )
        self.assertEqual(disagreements([light], rows), [])

    def test_the_reproduce_command_quotes_what_it_was_handed(self) -> None:
        # A support directory under `Application Support` has a space in it.
        self.earlier([])
        path = os.path.join(self.support, checks_autopkg.RECIPE_CHECKS_FILENAME)
        artifacts.publish(
            path,
            checks_autopkg.RECIPE_CHECKS_SCHEMA,
            {
                "cache_dir": "/Users/x/Library/Application Support/Downtimer/autopkg-cache",
                "checks": [
                    {
                        "app": "Odd",
                        "target": "local.install.Odd $(touch x)",
                        "verdict": "error",
                        "note": "boom",
                    }
                ],
            },
        )
        (row,) = resolutions.resolve_recipe_checks(self.status_path)
        self.assertEqual(
            row["items"][0]["command"],
            "autopkg run -vv --check 'local.install.Odd $(touch x)' "
            "-k 'CACHE_DIR=/Users/x/Library/Application Support/Downtimer/autopkg-cache'",
        )


class TheCliUpstreamAsk(unittest.TestCase):
    """The same refusal on the `.download` asks, which never retried and still must not."""

    def tool(self) -> cli_tools.CliTool:
        return cast(
            cli_tools.CliTool,
            {
                "name": "gh",
                "path": "/usr/local/bin/gh",
                "version": "2.80.0",
                "version_source": "flag",
                "recipe": "GitHubCLI",
                "recipe_types": ["download", "install"],
                "recipe_available": True,
                "signing": "ABCDE12345",
                "upstream_version": "",
                "currency": "",
                "upstream_refused": "",
                "upstream_carried_from_utc": "",
            },
        )

    def ask(self, cached: Optional[Dict[str, Any]]) -> Tuple[cli_tools.CliTool, List[List[str]]]:
        support = tempfile.mkdtemp(prefix="downtimer-rate-cli-")
        self.addCleanup(shutil.rmtree, support)
        if cached is not None:
            with open(os.path.join(support, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
                json.dump({"schema": 1, "tools": {"gh": cached}}, handle)
        calls: List[List[str]] = []

        def refused(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            calls.append(list(argv))
            return (
                1,
                "Processor: GitHubReleasesInfoProvider: Error: Unexpected GitHub API "
                "status code 403.\n",
                "Failed.\n",
            )

        tool = self.tool()
        with contextlib.redirect_stdout(io.StringIO()):
            cli_tools.check_upstream([tool], "/nonexistent/autopkg", "", refused, support)
        return tool, calls

    def test_a_refused_ask_is_asked_once(self) -> None:
        tool, calls = self.ask(None)
        self.assertEqual(len(calls), 1, "nothing on this path retries")
        self.assertEqual(tool["currency"], cli_tools.CURRENCY_UNKNOWN)
        self.assertEqual(tool["upstream_version"], "")
        self.assertIn("status code 403", tool["upstream_refused"])

    def test_a_refused_ask_keeps_the_last_figure_dated_by_its_fetch(self) -> None:
        # A year old: past every cache window, so it was asked, and refused.
        tool, calls = self.ask({"upstream_version": "2.81.0", "fetched_epoch": 1761300000})
        self.assertEqual(len(calls), 1)
        self.assertEqual(tool["upstream_version"], "2.81.0")
        self.assertEqual(tool["currency"], cli_tools.CURRENCY_BEHIND)
        self.assertEqual(tool["upstream_carried_from_utc"], "2025-10-24T10:00:00Z")
        line = "\n".join(cli_tools.describe([tool]))
        self.assertIn("GitHub rate limit; upstream as fetched 2025-10-24T10:00:00Z", line)

    def test_a_kept_figure_keeps_its_fetch_time_so_it_is_asked_again(self) -> None:
        support = tempfile.mkdtemp(prefix="downtimer-rate-cli-")
        self.addCleanup(shutil.rmtree, support)
        with open(os.path.join(support, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            json.dump(
                {
                    "schema": 1,
                    "tools": {"gh": {"upstream_version": "2.81.0", "fetched_epoch": 1761300000}},
                },
                handle,
            )

        def refused(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            return 1, "Unexpected GitHub API status code 429.\n", ""

        with contextlib.redirect_stdout(io.StringIO()):
            cli_tools.check_upstream([self.tool()], "/nonexistent/autopkg", "", refused, support)
        with open(os.path.join(support, cli_tools.UPSTREAM_CACHE_FILENAME)) as handle:
            saved = json.load(handle)["tools"]["gh"]
        self.assertEqual(saved["fetched_epoch"], 1761300000, "restamped, it would read as fresh")

    def test_a_figure_resolved_before_a_refusal_is_a_measurement(self) -> None:
        def resolved_then_refused(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            return 1, "{'version': '2.82.0'}\nUnexpected GitHub API status code 403.\n", ""

        tool = self.tool()
        with contextlib.redirect_stdout(io.StringIO()):
            cli_tools.check_upstream([tool], "/nonexistent/autopkg", "", resolved_then_refused)
        self.assertEqual(tool["upstream_version"], "2.82.0")
        self.assertEqual(tool["upstream_refused"], "")


class TheRunLock(unittest.TestCase):
    """One run per light: a second one does nothing, and a dead holder holds nothing."""

    def setUp(self) -> None:
        self.support = tempfile.mkdtemp(prefix="downtimer-run-lock-")
        self.addCleanup(shutil.rmtree, self.support)
        self.lock_path = os.path.join(self.support, "run-thirdparty.lock")

    def test_a_second_hold_is_refused_and_names_the_holder(self) -> None:
        with artifacts.run_lock(self.support, "thirdparty") as first:
            self.assertEqual(first, "")
            with artifacts.run_lock(self.support, "thirdparty") as second:
                self.assertRegex(
                    second, r"^pid {}, since \d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\dZ$".format(os.getpid())
                )
            # A different light is a different lock.
            with artifacts.run_lock(self.support, "git") as other:
                self.assertEqual(other, "")
        with artifacts.run_lock(self.support, "thirdparty") as after:
            self.assertEqual(after, "", "released when the holder's block ends")

    def test_a_pid_left_in_the_file_holds_nothing(self) -> None:
        # The file is not the lock: a pid file from a dead run would block here, and does not.
        with open(self.lock_path, "w") as handle:
            json.dump({"pid": 99999999, "since": "2026-10-27T05:25:46Z"}, handle)
        with artifacts.run_lock(self.support, "thirdparty") as holder:
            self.assertEqual(holder, "")

    def test_a_holder_that_dies_releases_the_light(self) -> None:
        # A real process takes the lock and is killed holding it, which no cleanup survives.
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import fcntl, json, os, sys\n"
                    "handle = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o644)\n"
                    "fcntl.flock(handle, fcntl.LOCK_EX)\n"
                    "os.write(handle, json.dumps({'pid': os.getpid(), 'since': 'then'}).encode())\n"
                    "print('held', flush=True)\n"
                    "sys.stdin.read()\n"
                ),
                self.lock_path,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(holder.stdout.readline().strip() if holder.stdout else "", "held")
            with artifacts.run_lock(self.support, "thirdparty") as busy:
                self.assertEqual(busy, "pid {}, since then".format(holder.pid))
        finally:
            holder.kill()
            holder.wait()
            for stream in (holder.stdin, holder.stdout):
                if stream:
                    stream.close()
        with artifacts.run_lock(self.support, "thirdparty") as after:
            self.assertEqual(after, "", "the kernel dropped the dead holder's lock")


class ASecondRunOfALight(unittest.TestCase):
    """The orchestrator's half: a busy light is skipped, untouched, and nothing is published."""

    def setUp(self) -> None:
        self.support = tempfile.mkdtemp(prefix="downtimer-second-run-")
        self.addCleanup(shutil.rmtree, self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.config: Dict[str, Any] = {"status_path": self.status_path}

    def never(self, light_key: str, config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
        raise AssertionError("ran {} while another process held it".format(light_key))

    def test_iter_checks_skips_a_light_another_run_holds(self) -> None:
        progress.publish(self.support, "thirdparty", "recipe checks", 3, 10)
        busy: List[str] = []
        output = io.StringIO()
        with (
            artifacts.run_lock(self.support, "thirdparty") as holder,
            unittest.mock.patch.object(downtimer, "run_one_check", self.never),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(holder, "")
            lights = list(downtimer.iter_checks(self.config, ["thirdparty"], False, busy))
        self.assertEqual(lights, [])
        self.assertEqual(busy, ["thirdparty"])
        self.assertRegex(
            output.getvalue(),
            r"thirdparty is already running \(pid {}, since [0-9TZ:-]+\); this run did "
            r"nothing".format(os.getpid()),
        )
        # The running light's count is the running light's, and stays.
        self.assertEqual((progress.read(self.support, "thirdparty") or {}).get("done"), 3)

    def test_main_publishes_nothing_and_exits_already_running(self) -> None:
        loaded = dict(self.config)
        patches: List[ContextManager[Any]] = [
            unittest.mock.patch.object(dtcommon, "open_log_file", return_value=None),
            unittest.mock.patch.object(dtconfig, "load_config", return_value=(loaded, "")),
            unittest.mock.patch.object(
                dependencies, "running_interpreter_is_approved", return_value=(True, "fixture")
            ),
            unittest.mock.patch.object(downtimer, "run_one_check", self.never),
            unittest.mock.patch.object(
                downtimer, "publish_pass", side_effect=AssertionError("published")
            ),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            with artifacts.run_lock(self.support, "thirdparty"):
                code = downtimer.main(
                    [
                        "downtimer.py",
                        "--no-splay",
                        "--only",
                        "thirdparty",
                        "--status",
                        self.status_path,
                    ]
                )
        self.assertEqual(code, downtimer.EXIT_ALREADY_RUNNING)
        self.assertEqual(sorted(os.listdir(self.support)), ["checks.lock", "run-thirdparty.lock"])

    def test_the_already_running_status_is_outside_the_fatal_ladder(self) -> None:
        fatal = [
            value
            for name, value in vars(downtimer).items()
            if name.startswith("EXIT_") and name != "EXIT_ALREADY_RUNNING"
        ]
        self.assertEqual(sorted(fatal), list(range(1, len(fatal) + 1)))
        self.assertNotIn(downtimer.EXIT_ALREADY_RUNNING, fatal)

    def test_a_light_that_runs_holds_its_lock_until_it_is_published(self) -> None:
        # Held across the yield: the caller publishes before another run can take the light.
        def lands(light_key: str, config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
            return dtcommon.make_light(light_key, light_key, True, "fine", [])

        with (
            unittest.mock.patch.object(downtimer, "run_one_check", lands),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            checks = downtimer.iter_checks(self.config, ["thirdparty"], False, [])
            next(checks)
            with artifacts.run_lock(self.support, "thirdparty") as while_publishing:
                self.assertTrue(while_publishing, "taken while the caller still publishes")
            self.assertEqual(list(checks), [])
        with artifacts.run_lock(self.support, "thirdparty") as afterwards:
            self.assertEqual(afterwards, "")


class AnUpdateSwapAndAWaitingRun(unittest.TestCase):
    """The checks lock, held shared from before the start delay, and the replaced-bundle stop."""

    def setUp(self) -> None:
        self.support = tempfile.mkdtemp(prefix="downtimer-checks-lock-")
        self.addCleanup(shutil.rmtree, self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.lock_path = os.path.join(self.support, artifacts.CHECKS_LOCK_FILENAME)
        self.ran: List[str] = []

    def swap_could_take_it(self) -> bool:
        """What the app's install asks: the checks lock exclusively, without waiting."""
        handle = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(handle)

    def lands(self, light_key: str, config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
        self.ran.append(light_key)
        return dtcommon.make_light(light_key, light_key, True, "fine", [])

    def main(self, *patches: ContextManager[Any]) -> int:
        loaded: Dict[str, Any] = {"status_path": self.status_path}
        stubs: List[ContextManager[Any]] = [
            unittest.mock.patch.object(dtcommon, "open_log_file", return_value=None),
            unittest.mock.patch.object(dtconfig, "load_config", return_value=(loaded, "")),
            unittest.mock.patch.object(
                dependencies, "running_interpreter_is_approved", return_value=(True, "fixture")
            ),
            unittest.mock.patch.object(downtimer, "run_one_check", self.lands),
            unittest.mock.patch.object(downtimer, "publish_pass", return_value=([], None)),
            unittest.mock.patch.object(downtimer, "record_process"),
            unittest.mock.patch.object(downtimer.churn, "record", return_value=""),
            contextlib.redirect_stdout(io.StringIO()),
        ]
        with contextlib.ExitStack() as stack:
            for stub in stubs + list(patches):
                stack.enter_context(stub)
            argv = ["downtimer.py", "--splay", "60", "--only", "thirdparty"]
            return downtimer.main(argv + ["--status", self.status_path])

    def test_the_lights_processes_share_it(self) -> None:
        with artifacts.checks_lock(self.support) as first:
            with artifacts.checks_lock(self.support) as second:
                self.assertEqual((first, second), (True, True))
                self.assertFalse(self.swap_could_take_it())
        self.assertTrue(self.swap_could_take_it(), "released when the block ends")

    def test_it_is_free_in_the_start_delay_and_held_while_the_light_runs(self) -> None:
        # Up to 30 minutes asleep: an update the user asked for never waits for that.
        free: List[Tuple[str, bool]] = []

        def delay(maximum_seconds: int, label: str) -> float:
            free.append(("delay", self.swap_could_take_it()))
            return 0.0

        def lands(light_key: str, config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
            free.append(("light", self.swap_could_take_it()))
            return self.lands(light_key, config, bootstrap)

        code = self.main(
            unittest.mock.patch.object(dtcommon, "splay_and_wait", delay),
            unittest.mock.patch.object(downtimer, "run_one_check", lands),
        )
        self.assertEqual(code, 0)
        self.assertEqual(free, [("delay", True), ("light", False)])
        self.assertEqual(self.ran, ["thirdparty"])
        self.assertTrue(self.swap_could_take_it(), "released when the run ends")

    def test_a_run_starting_during_a_swap_does_nothing(self) -> None:
        handle = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, handle)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code = self.main(unittest.mock.patch.object(dtcommon, "splay_and_wait", return_value=0.0))
        self.assertEqual(code, downtimer.EXIT_ALREADY_RUNNING)
        self.assertEqual(self.ran, [])

    def test_a_bundle_replaced_in_the_start_delay_stops_before_the_light_runs(self) -> None:
        # No swap waits for a sleeping run: it notices once it wakes, before any light starts.
        replaced: List[bool] = [False]

        def delay(maximum_seconds: int, label: str) -> float:
            replaced[0] = True
            return 0.0

        code = self.main(
            unittest.mock.patch.object(dtcommon, "splay_and_wait", delay),
            unittest.mock.patch.object(downtimer, "replaced_since_start", lambda: replaced[0]),
        )
        self.assertEqual(code, downtimer.EXIT_ALREADY_RUNNING)
        self.assertEqual(self.ran, [])
        with artifacts.run_lock(self.support, "thirdparty") as holder:
            self.assertEqual(holder, "", "the run lock was released")

    def test_the_file_the_process_started_from_is_unchanged_in_a_test(self) -> None:
        self.assertFalse(downtimer.replaced_since_start())


if __name__ == "__main__":
    unittest.main()
