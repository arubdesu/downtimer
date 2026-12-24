"""Homebrew's cask paths as removal hints: the matching rule, the delta refresh, and the removal.

Every fetch is a scripted fake that fails the test when asked something it was not told to
expect; every path is a fixture under a temp directory, so nothing reads this Mac's Library or
the network.
"""

import glob
import json
import os
import plistlib
import shlex
import tempfile
import threading
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple

import app_removal
import artifacts
import binary_version
import cask_hints
import cli_removal
import download_gate
import dtcommon
import github_budget
import host_guard
import resolution_model
import test_cli_removal

BUNDLE_ID = "com.example.Dusty"
OLD_SHA = "a" * 40
NEW_SHA = "b" * 40
DAY = 24 * 60 * 60


def cask(token: str, app: str = "Dusty.app", ids: Tuple[str, ...] = (BUNDLE_ID,), **extra: Any):
    """A cask as Homebrew's API writes one: `app`, an `uninstall` quitting the first id, and a
    `zap` trashing a preference file named for each id plus `paths`."""
    paths = ["~/Library/Preferences/{}.plist".format(each) for each in ids]
    paths += extra.pop("paths", [])
    artifacts_list: List[Dict[str, Any]] = [{"app": [app]}]
    if ids:
        artifacts_list.append({"uninstall": [{"quit": ids[0]}]})
    artifacts_list.append({"zap": [{"trash": paths}]})
    document = {"token": token, "artifacts": artifacts_list, "tap_git_head": OLD_SHA}
    document.update(extra)
    return document


class Http:
    """formulae.brew.sh, scripted per URL: (status, etag, body). Unscripted URLs fail."""

    def __init__(self, answers: Dict[str, Tuple[int, str, str]]) -> None:
        self.answers = answers
        self.asked: List[Tuple[str, str]] = []

    def __call__(self, url: str, etag: str) -> Tuple[int, str, str, str]:
        self.asked.append((url, etag))
        if url not in self.answers:
            raise AssertionError("unexpected fetch of " + url)
        status, new_etag, body = self.answers[url]
        if status == 0:
            return 0, "", "", "curl 6 for " + url
        return status, new_etag, body, ""


class GitHub:
    """api.github.com, scripted per path: (status, body). Unscripted paths fail."""

    def __init__(self, answers: Dict[str, Tuple[int, str]]) -> None:
        self.answers = answers
        self.asked: List[str] = []

    def __call__(self, url: str) -> Tuple[int, Dict[str, str], str, str]:
        path = url.replace("https://api.github.com/", "")
        self.asked.append(path)
        if path not in self.answers:
            raise AssertionError("unexpected GitHub ask " + path)
        status, body = self.answers[path]
        headers = {"x-ratelimit-remaining": "0"} if status == 403 else {}
        return status, headers, body, ""


def compare(files: List[Dict[str, Any]], commits: int = 1, total: Optional[int] = None) -> str:
    shas = ["c" * 39 + str(index % 10) for index in range(commits - 1)] + [NEW_SHA]
    return json.dumps(
        {
            "files": files,
            "commits": [{"sha": sha} for sha in shas[-commits:]] if commits else [],
            "total_commits": commits if total is None else total,
        }
    )


def downloads(reasons: List[str]) -> download_gate.Gate:
    reading: download_gate.Reading = {
        "state": "normal",
        "expensive": False,
        "constrained": False,
        "note": "",
        "low_power": None,
    }
    return {
        "reasons": reasons,
        "threshold_bytes": 200 * download_gate.BYTES_PER_MB,
        "check_anyway": False,
        "enabled": True,
        "reading": reading,
        "skipped": {},
        "lock": threading.Lock(),
    }


class MatchingTests(unittest.TestCase):
    def index(self, *casks: Dict[str, Any]) -> Dict[str, Any]:
        return {"index": {each["token"]: cask_hints.summarize(each) for each in casks}}

    def test_the_name_and_the_bundle_id_must_both_match(self) -> None:
        state = self.index(
            cask("dusty"),
            cask("dusty-name-only", ids=("com.other.Dusty",)),
            cask("dusty-id-only", app="Other.app"),
        )
        self.assertEqual(
            cask_hints.match(state, "/Applications/Dusty.app", BUNDLE_ID),
            (cask_hints.MATCHED, ["dusty"]),
        )
        self.assertEqual(
            cask_hints.match(state, "/Applications/Dusty.app", "com.nobody.App"),
            (cask_hints.NO_MATCH, []),
        )

    def test_two_casks_matching_one_app_is_ambiguous_and_neither_is_used(self) -> None:
        state = self.index(cask("dusty"), cask("dusty@beta"))
        self.assertEqual(
            cask_hints.match(state, "/Applications/Dusty.app", BUNDLE_ID),
            (cask_hints.AMBIGUOUS, ["dusty", "dusty@beta"]),
        )

    def test_a_cask_whose_variations_replace_its_artifacts_is_not_used(self) -> None:
        state = self.index(cask("dusty", variations={"arm64_sequoia": {"artifacts": []}}))
        self.assertEqual(
            cask_hints.match(state, "/Applications/Dusty.app", BUNDLE_ID),
            (cask_hints.NO_MATCH, ["dusty"]),
        )

    def test_a_renamed_install_matches_by_its_target(self) -> None:
        renamed = cask("dusty")
        renamed["artifacts"][0] = {"app": ["Dusty Installer.app"], "target": "$APPDIR/Dusty.app"}
        self.assertEqual(
            cask_hints.match(self.index(renamed), "/Applications/Dusty.app", BUNDLE_ID)[0],
            cask_hints.MATCHED,
        )

    def test_bundle_ids_come_from_quit_signal_launchctl_and_whole_path_components(self) -> None:
        found = cask_hints.stanza_ids(
            {
                "quit": "com.a.Quit",
                "signal": [["TERM", "com.a.Signal"]],
                "launchctl": ["com.a.Label"],
                "trash": [
                    "~/Library/Saved Application State/com.a.State.savedState",
                    "~/Library/Caches/com.a.*",
                ],
                "rmdir": "~/Library/Application Support/com.a.Folder",
            }
        )
        self.assertEqual(
            found,
            {"com.a.Quit", "com.a.Signal", "com.a.Label", "com.a.State", "com.a.Folder"},
            "a glob is not an id",
        )

    def test_never_fetched_is_unfetched_not_no_match(self) -> None:
        self.assertEqual(
            cask_hints.match({}, "/Applications/Dusty.app", BUNDLE_ID)[0], cask_hints.UNFETCHED
        )


class RefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.support = os.path.realpath(scratch.name)
        self.installed = [("/Applications/Dusty.app", BUNDLE_ID)]
        self.now = 1_800_000_000.0

    def stored(self) -> Dict[str, Any]:
        document, error = artifacts.load(
            os.path.join(self.support, cask_hints.HINTS_FILENAME), cask_hints.HINTS_SCHEMA
        )
        self.assertEqual(error, "")
        return document

    def store(self, **fields: Any) -> None:
        state: Dict[str, Any] = {
            "index": {"dusty": cask_hints.summarize(cask("dusty"))},
            "casks": {"dusty": {"etag": '"e1"', "fetched_utc": "x", "hints": []}},
            "last_sha": OLD_SHA,
            "full_fetched_epoch": int(self.now) - DAY,
            "last_bytes": 2000,
        }
        state.update(fields)
        artifacts.publish(
            os.path.join(self.support, cask_hints.HINTS_FILENAME), cask_hints.HINTS_SCHEMA, state
        )

    def refresh(self, http: Http, github: GitHub, **kwargs: Any) -> str:
        return cask_hints.refresh(
            self.support,
            self.installed,
            kwargs.pop("enabled", True),
            kwargs.pop("github_gate", None),
            kwargs.pop("downloads", None),
            github_fetch=github,
            http_fetch=http,
            now=kwargs.pop("now", self.now),
        )

    def test_the_first_run_fetches_the_full_list_once_and_keeps_the_installed_apps_hints(
        self,
    ) -> None:
        body = json.dumps([cask("dusty"), cask("other", app="Other.app", ids=("com.o.O",))])
        http = Http({cask_hints.FULL_LIST_URL: (200, '"full"', body)})
        line = self.refresh(http, GitHub({}))
        state = self.stored()
        self.assertEqual(state["last_sha"], OLD_SHA, "the list's tap_git_head")
        self.assertEqual(sorted(state["index"]), ["dusty", "other"])
        self.assertEqual(list(state["casks"]), ["dusty"], "hints only for an installed match")
        self.assertEqual(state["last_bytes"], len(body))
        self.assertNotIn("stale", state)
        self.assertIn("current", line)
        self.assertEqual(http.asked, [(cask_hints.FULL_LIST_URL, "")])

    def test_a_delta_refetches_only_a_changed_cask_matching_an_installed_app(self) -> None:
        self.store()
        files = [
            {"filename": "Casks/d/dusty.rb", "status": "modified"},
            {"filename": "Casks/z/zzz.rb", "status": "modified"},
            {"filename": "Casks/g/gone.rb", "status": "removed"},
            {"filename": "README.md", "status": "modified"},
        ]
        github = GitHub(
            {cask_hints.COMPARE_PATH.format(base=OLD_SHA): (200, compare(files, commits=3))}
        )
        url = cask_hints.CASK_URL.format(token="dusty")
        changed = cask("dusty", paths=["~/Library/Dusty Extras"])
        http = Http({url: (200, '"e2"', json.dumps(changed))})
        self.refresh(http, github)
        state = self.stored()
        self.assertEqual(http.asked, [(url, '"e1"')], "conditional on the stored ETag")
        self.assertEqual(state["last_sha"], NEW_SHA, "the compare's newest commit")
        self.assertEqual(state["casks"]["dusty"]["etag"], '"e2"')
        self.assertIn(
            "~/Library/Dusty Extras", [hint["path"] for hint in state["casks"]["dusty"]["hints"]]
        )
        self.assertEqual(len(github.asked), 1, "one GitHub call per run")

    def test_not_modified_keeps_the_stored_cask(self) -> None:
        self.store()
        files = [{"filename": "Casks/d/dusty.rb", "status": "modified"}]
        github = GitHub({cask_hints.COMPARE_PATH.format(base=OLD_SHA): (200, compare(files))})
        url = cask_hints.CASK_URL.format(token="dusty")
        self.refresh(Http({url: (304, '"e1"', "")}), github)
        self.assertEqual(self.stored()["casks"]["dusty"]["etag"], '"e1"')

    def test_a_removed_cask_leaves_the_index(self) -> None:
        self.store()
        files = [{"filename": "Casks/d/dusty.rb", "status": "removed"}]
        github = GitHub({cask_hints.COMPARE_PATH.format(base=OLD_SHA): (200, compare(files))})
        self.refresh(Http({}), github)
        self.assertNotIn("dusty", self.stored()["index"])

    def test_an_overflowing_compare_waits_a_week_for_the_full_list(self) -> None:
        self.store()
        files = [
            {"filename": "Casks/x/x{}.rb".format(index), "status": "modified"}
            for index in range(cask_hints.COMPARE_FILE_CAP)
        ]
        github = GitHub({cask_hints.COMPARE_PATH.format(base=OLD_SHA): (200, compare(files))})
        line = self.refresh(Http({}), github)
        state = self.stored()
        self.assertIn("at most weekly", state["stale"])
        self.assertEqual(state["last_sha"], OLD_SHA, "not moved, so the next run asks again")
        self.assertIn("stale", line)
        # A week after the last full list, the overflow fetches it again.
        body = json.dumps([cask("dusty")])
        http = Http({cask_hints.FULL_LIST_URL: (200, "", body)})
        self.refresh(http, github, now=self.now + 7 * DAY)
        self.assertEqual(http.asked, [(cask_hints.FULL_LIST_URL, "")])
        self.assertNotIn("stale", self.stored())

    def test_more_commits_than_the_compare_lists_is_an_overflow_too(self) -> None:
        self.store()
        github = GitHub(
            {cask_hints.COMPARE_PATH.format(base=OLD_SHA): (200, compare([], commits=2, total=900))}
        )
        self.refresh(Http({}), github)
        self.assertIn("at most weekly", self.stored()["stale"])

    def test_a_failed_fetch_says_stale_and_keeps_the_data(self) -> None:
        self.store()
        files = [{"filename": "Casks/d/dusty.rb", "status": "modified"}]
        github = GitHub({cask_hints.COMPARE_PATH.format(base=OLD_SHA): (200, compare(files))})
        url = cask_hints.CASK_URL.format(token="dusty")
        self.refresh(Http({url: (0, "", "")}), github)
        state = self.stored()
        self.assertIn("curl 6", state["stale"])
        self.assertEqual(state["casks"]["dusty"]["etag"], '"e1"', "kept, never guessed")
        self.assertEqual(state["last_sha"], OLD_SHA)

    def test_githubs_refusal_closes_the_gate_and_says_stale(self) -> None:
        self.store()
        github = GitHub({cask_hints.COMPARE_PATH.format(base=OLD_SHA): (403, "rate limit")})
        gate = github_budget.open_gate({})
        self.refresh(Http({}), github, github_gate=gate)
        self.assertTrue(github_budget.closed_note(gate))
        self.assertIn(github_budget.RATE_LIMIT_NOTE, self.stored()["stale"])

    def test_low_power_low_data_a_closed_gate_and_the_setting_each_skip_every_fetch(
        self,
    ) -> None:
        closed = github_budget.open_gate({})
        github_budget.note_refusal(closed, github_budget.RATE_LIMIT_NOTE)
        for name, kwargs in (
            ("low power", {"downloads": downloads([download_gate.REASON_LOW_POWER])}),
            ("github", {"github_gate": closed}),
            ("off", {"enabled": False}),
        ):
            with self.subTest(name):
                self.store()
                # Both fakes fail on any ask: a skip makes none.
                self.refresh(Http({}), GitHub({}), **kwargs)
                self.assertTrue(self.stored()["stale"])
        # On a low data connection a small last transfer still runs, an unrecorded one does not.
        self.store(last_bytes=None)
        self.refresh(Http({}), GitHub({}), downloads=downloads([download_gate.REASON_LOW_DATA]))
        self.assertIn("no recorded download size", self.stored()["stale"])


class RemovalHintTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = os.path.realpath(scratch.name)
        self.home = os.path.join(self.root, "home")
        self.support = os.path.join(self.root, "support")
        self.agents = os.path.join(self.home, "Library", "LaunchAgents")
        os.makedirs(self.agents)
        os.makedirs(self.support)
        self.app = os.path.join(self.root, "Applications", "Dusty.app")
        os.makedirs(os.path.join(self.app, "Contents"))
        with open(os.path.join(self.app, "Contents", "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleIdentifier": BUNDLE_ID}, handle)
        for target, attribute, value in (
            (app_removal, "HOME", self.home),
            (
                app_removal,
                "LAUNCHD_DIRECTORIES",
                (
                    "{home}/Library/LaunchAgents",
                    os.path.join(self.root, "none"),
                    os.path.join(self.root, "none2"),
                ),
            ),
            (cli_removal, "PKGUTIL", os.path.join(self.root, "pkgutil")),
            (binary_version, "RECEIPTS_DIRECTORY", os.path.join(self.root, "no-receipts")),
            (binary_version, "receipt_catalog", lambda directory="": {}),
            (dtcommon, "run", test_cli_removal.Pkgutil()),
        ):
            patcher: Any = unittest.mock.patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def in_home(self, relative: str) -> str:
        path = os.path.join(self.home, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("x" * 100)
        return path

    def hints(self, paths: List[str], **state: Any) -> None:
        document: Dict[str, Any] = {
            "index": {"dusty": cask_hints.summarize(cask("dusty"))},
            "casks": {
                "dusty": {
                    "etag": "",
                    "fetched_utc": "2026-12-18T00:00:00Z",
                    "hints": [
                        {"stanza": "zap", "directive": "trash", "path": path} for path in paths
                    ],
                }
            },
            "last_sha": OLD_SHA,
        }
        document.update(state)
        artifacts.publish(
            os.path.join(self.support, cask_hints.HINTS_FILENAME),
            cask_hints.HINTS_SCHEMA,
            document,
        )

    def item(self, munki: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        rows = [
            resolution_model.make_resolution(
                category="unused-apps",
                title="1 app",
                detail="",
                items=[resolution_model.item("Dusty", self.app)],
            )
        ]
        app_removal.attach(rows, {self.app: munki} if munki else None, self.support)
        return dict(rows[0]["items"][0])

    def test_an_existing_hint_goes_to_the_full_removal_and_the_kept_note_only(self) -> None:
        extra = self.in_home("Library/Dusty Extras/data")
        self.hints(["~/Library/Dusty Extras", "~/Library/Never Created"])
        entry = self.item()
        folder = os.path.dirname(extra)
        self.assertIn(folder, shlex.split(entry["remove_full_command"]))
        self.assertNotIn(folder, shlex.split(entry["remove_command"]), "never the default")
        self.assertNotIn(
            os.path.join(self.home, "Library", "Never Created"), entry["remove_full_command"]
        )
        self.assertIn("Homebrew cask dusty's paths (1 folder", entry["remove_note"])
        self.assertIn("adds 1 path to Copy Full Removal", entry["remove_note"])

    def test_a_launchd_plist_hint_runs_code_so_it_goes_to_the_default(self) -> None:
        plist = self.in_home("Library/LaunchAgents/com.example.dusty.updater.plist")
        self.hints(["~/Library/LaunchAgents/com.example.dusty.updater.plist"])
        words = shlex.split(self.item()["remove_command"])
        user = "gui/{}".format(os.getuid())
        self.assertEqual(words[:5], ["{", "launchctl", "bootout", user, plist])
        self.assertIn(plist, words[words.index("rm") :])

    def test_with_munkis_removal_first_a_running_hint_moves_to_the_full_removal(self) -> None:
        plist = self.in_home("Library/LaunchAgents/com.example.dusty.updater.plist")
        self.hints(["~/Library/LaunchAgents/com.example.dusty.updater.plist"])
        entry = self.item({"command": "sudo /usr/local/munki/removepackages x", "note": "munki"})
        self.assertEqual(entry["remove_command"], "sudo /usr/local/munki/removepackages x")
        self.assertIn(plist, shlex.split(entry["remove_full_command"]))

    def test_a_glob_is_expanded_by_the_daemon_and_standard_folders_are_refused(self) -> None:
        one = self.in_home("Library/Caches/dusty-a/x")
        two = self.in_home("Library/Caches/dusty-b/x")
        self.in_home("Library/Application Support/keep")
        self.hints(["~/Library/Caches/dusty-*", "~/Library/Application Support", "~", "/"])
        full = shlex.split(self.item()["remove_full_command"])
        self.assertIn(os.path.dirname(one), full)
        self.assertIn(os.path.dirname(two), full)
        self.assertNotIn("*", " ".join(full))
        for refused in (os.path.join(self.home, "Library", "Application Support"), self.home, "/"):
            self.assertNotIn(refused, full)

    def guarded_item(self) -> Dict[str, Any]:
        """`item`, refusing a listing inside another app's data whether or not host_guard runs."""
        with host_guard.app_data_listings_refused(app_removal.app_data_roots()):
            return self.item()

    def test_a_path_inside_another_apps_data_is_counted_and_never_sized(self) -> None:
        self.in_home("Library/Dusty Extras/data")
        support = os.path.dirname(self.in_home("Library/Application Support/Dusty/Data/x"))
        container = os.path.dirname(self.in_home("Library/Containers/com.example.dusty.extra/x"))
        self.hints(
            [
                "~/Library/Dusty Extras",
                "~/Library/Application Support/Dusty/Data",
                "~/Library/Containers/com.example.dusty.extra",
            ]
        )
        entry = self.guarded_item()
        self.assertIn(
            "Homebrew cask dusty's paths (3 folders, at least 100 bytes; 2 paths size not read: "
            "reading inside one can ask for access)",
            entry["remove_note"],
        )
        full = shlex.split(entry["remove_full_command"])
        self.assertIn(support, full, "moved like any other path, only its size is not read")
        self.assertIn(container, full)

    def test_a_wildcard_inside_another_apps_data_is_not_expanded_and_matches_unknown(self) -> None:
        inside = os.path.dirname(self.in_home("Library/Application Support/Dusty/cache-1/x"))
        grouped = "~/Library/Group Containers/ABCDE12345.dusty/*"
        self.in_home("Library/Group Containers/ABCDE12345.dusty/state")
        top = os.path.dirname(self.in_home("Library/Application Support/dusty-top/x"))
        self.hints(
            [
                "~/Library/Application Support/Dusty/cache-*",
                grouped,
                "~/Library/Application Support/dusty-*",
            ]
        )
        entry = self.guarded_item()
        full = shlex.split(entry["remove_full_command"])
        self.assertNotIn(inside, full)
        self.assertIn(top, full, "a wildcard that lists the root itself is expanded")
        note = entry["remove_note"]
        self.assertIn("Homebrew cask dusty's 2 patterns: matches unknown", note)
        self.assertIn("Not expanded, so what they match is unknown, not none", note)
        self.assertIn("`~/Library/Application Support/Dusty/cache-*`, because listing", note)
        self.assertIn("`{}`".format(grouped), note)

    def test_the_listing_guard_refuses_a_glob_inside_a_container(self) -> None:
        self.in_home("Library/Containers/com.example.dusty/x")
        pattern = os.path.join(self.home, "Library", "Containers", "com.example.dusty", "*")
        with host_guard.app_data_listings_refused(app_removal.app_data_roots()):
            with self.assertRaises(host_guard.HostRefused):
                glob.glob(pattern)
        host_guard.REFUSED.pop()  # the refusal this test asked for, not a finding

    def test_an_ambiguous_or_stale_cask_says_so(self) -> None:
        self.hints(
            [],
            index={
                "dusty": cask_hints.summarize(cask("dusty")),
                "dusty@beta": cask_hints.summarize(cask("dusty@beta")),
            },
        )
        self.assertIn("dusty, dusty@beta all name this app", self.item()["remove_note"])
        self.in_home("Library/Dusty Extras/data")
        self.hints(["~/Library/Dusty Extras"], stale="compare failed: curl 6")
        self.assertIn("it is stale (compare failed: curl 6)", self.item()["remove_note"])

    def test_never_fetched_adds_nothing_and_says_so(self) -> None:
        entry = self.item()
        self.assertIn("Homebrew's cask data has not been fetched", entry["remove_note"])
        self.assertIn("Jamf's removal is not read", entry["remove_note"])


if __name__ == "__main__":
    unittest.main()
