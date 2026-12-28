"""A checkout that is already shallow, and the destination a shallow clone is offered.

The row's own advice made `fleet.shallow`, a depth-1 clone with no submodules whose packs are
fleet's tree at one commit, and the next light listed it again as larger than it needs to be,
with a command cloning it to `fleet.shallow.shallow`. Depth 1 is as small as a clone gets, and
the one smaller arrangement is the decision *Partial clone (`--filter=blob:none`) - rejected*.
"""

import datetime
import os
import shutil
import tempfile
import threading
import unittest
import unittest.mock
from typing import Any, Dict, List

import artifacts
import checks_git
import dependencies
import dtcommon
import recheck_scenes
import resolutions
import resolvers_git

MEGABYTE = 1024 * 1024


class AShallowCheckoutHasNothingLeftToDrop(unittest.TestCase):
    def setUp(self) -> None:
        self.scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-shallow-"))
        self.addCleanup(shutil.rmtree, self.scene.root, True)

    def shallow_clone(self, scene: recheck_scenes.Scene, name: str) -> str:
        """A real `git clone --depth 1` of a fixture origin, with a pack over a 1MB floor."""
        scene.repository(name, branch="main")
        origin = os.path.join(scene.root, "origins", name + ".git")
        path = os.path.join(scene.root, "GitHub", name + ".shallow")
        scene.git(scene.root, "clone", "--quiet", "--depth", "1", "file://" + origin, path)
        with open(os.path.join(path, ".git", "objects", "pack", "big.pack"), "wb") as handle:
            handle.write(b"\0" * 2 * MEGABYTE)
        return path

    def inspect(self, path: str, floor_bytes: int) -> Dict[str, Any]:
        with unittest.mock.patch.object(
            checks_git, "days_since_own_commit", return_value=checks_git.NEVER_COMMITTED
        ):
            _, _, record = checks_git.inspect_repo(
                path, False, recheck_scenes.GIT, own_remotes=[], reference_floor_bytes=floor_bytes
            )
        return record

    def listed_as(self, scene: recheck_scenes.Scene, path: str) -> None:
        """git-repos.json naming `path` a reference clone, as a light run before it changed."""
        scene.write_artifact(
            resolvers_git.GIT_RECORDS_FILENAME,
            checks_git.GIT_RECORDS_SCHEMA,
            {
                "repos": [
                    {
                        "name": os.path.basename(path),
                        "path": path,
                        "reference_clone": True,
                        "problems": [],
                        "remote_url": "https://example.invalid/fleet.git",
                        "own_commit_age_days": -1,
                        "remediation_class": checks_git.CLASS_CLEAN,
                    }
                ]
            },
        )

    def test_a_shallow_checkout_without_submodules_is_not_a_reference_clone(self) -> None:
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "fleet")
            self.assertTrue(checks_git.shallow_checkout(path))
            record = self.inspect(path, MEGABYTE)
            self.assertGreaterEqual(record["pack_bytes"], 2 * MEGABYTE, "over the floor")
            self.assertTrue(record["shallow"])
            self.assertFalse(record["reference_clone"], "the light listed a depth-1 clone")
            # The resolver, from a record that still says so, by the same predicate.
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1
            self.assertEqual(
                resolvers_git.resolve_reference_clones(scene.status_path, scene.config), []
            )

    def test_shallow_with_submodule_history_is_listed_with_an_in_place_command(self) -> None:
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            scene.repository("vendorlib", branch="main")
            library = os.path.join(scene.root, "origins", "vendorlib.git")
            scene.git(
                path,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                "--quiet",
                library,
                "vendor",
            )
            scene.git(path, "commit", "--quiet", "-m", "vendor")
            self.assertTrue(checks_git.submodule_history_present(path))
            record = self.inspect(path, 1024 * MEGABYTE)
            self.assertTrue(record["reference_clone"], "submodule history at any size")
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            (row,) = resolvers_git.resolve_reference_clones(
                scene.status_path, scene.config, live=True
            )
            (entry,) = row["items"]
            self.assertNotIn("git clone", entry["command"], "re-cloning a shallow clone")
            self.assertIn("submodule deinit --all --force", entry["command"])
            self.assertIn("rm -rf " + os.path.join(path, ".git", "modules"), entry["command"])
            self.assertIn("already shallow", entry["name"])
            # A commit inside the submodule that no remote has: removing its history loses it.
            vendor = os.path.join(path, "vendor")
            with open(os.path.join(vendor, "LOCAL"), "w") as handle:
                handle.write("mine\n")
            scene.git(vendor, "add", "LOCAL")
            scene.git(vendor, "commit", "--quiet", "-m", "local")
            (row,) = resolvers_git.resolve_reference_clones(
                scene.status_path, scene.config, live=True
            )
            (entry,) = row["items"]
            self.assertEqual(entry["command"], "", "removal offered over unpushed work")
            self.assertIn("local work", entry["name"])
            self.assertIn("1 commit no remote-tracking ref reaches", entry["name"])

    def stored(self, scene: recheck_scenes.Scene, record: Dict[str, Any]) -> str:
        """The item name the report gives `record` read from git-repos.json, no walk run."""
        scene.write_artifact(
            resolvers_git.GIT_RECORDS_FILENAME, checks_git.GIT_RECORDS_SCHEMA, {"repos": [record]}
        )
        with unittest.mock.patch.object(
            checks_git, "submodule_local_work", side_effect=AssertionError("walked")
        ):
            (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config)
        (entry,) = row["items"]
        return str(entry["name"]) + (" [no command]" if not entry["command"] else "")

    def test_the_report_reads_the_lights_walk_and_only_the_recheck_walks_again(self) -> None:
        # A walk is hundreds of git launches for a checkout with many submodules, and a report
        # is built on every light run: the light walks once and stores it on the record.
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            scene.repository("vendorlib", branch="main")
            library = os.path.join(scene.root, "origins", "vendorlib.git")
            scene.git(
                path,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                "--quiet",
                library,
                "vendor",
            )
            scene.git(path, "commit", "--quiet", "-m", "vendor")
            record = self.inspect(path, 1024 * MEGABYTE)
            self.assertEqual(record["submodule_local_work"], [], "the light walked it")
            scene.write_artifact(
                resolvers_git.GIT_RECORDS_FILENAME,
                checks_git.GIT_RECORDS_SCHEMA,
                {"repos": [record]},
            )
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            with unittest.mock.patch.object(
                checks_git, "submodule_local_work", side_effect=AssertionError("walked")
            ):
                (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config)
            (entry,) = row["items"]
            self.assertIn("submodule deinit --all --force", entry["command"])
            # The Re-check walks live, and finds what changed since the light.
            with open(os.path.join(path, "vendor", "scratch.txt"), "w") as handle:
                handle.write("mine\n")
            (row,) = resolvers_git.resolve_reference_clones(
                scene.status_path, scene.config, live=True
            )
            (entry,) = row["items"]
            self.assertEqual(entry["command"], "")
            self.assertIn("vendor (untracked files)", entry["name"])
            # That walk is recorded, so the next report build, from any light, reads it rather
            # than the light's older one; before, the next publish handed the command back.
            (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config)
            (entry,) = row["items"]
            self.assertEqual(entry["command"], "", "a publish undid the Re-check")
            self.assertIn("vendor (untracked files)", entry["name"])
            os.remove(os.path.join(scene.support, resolvers_git.SUBMODULE_WALKS_FILENAME))
            os.remove(os.path.join(path, "vendor", "scratch.txt"))
            # A record from before the light walked hands over nothing and says so.
            unwalked = {
                key: value for key, value in record.items() if key != "submodule_local_work"
            }
            self.assertIn(
                "submodules not read since the Git light ran, no command, ",
                self.stored(scene, unwalked),
            )
            self.assertTrue(self.stored(scene, unwalked).endswith("[no command]"))
            # A walk older than GIT_RECORDS_FRESH_HOURS hands over nothing, however clean.
            hours_ago = dtcommon.utc_now() - datetime.timedelta(hours=4)
            old = dict(record, submodule_walked_utc=hours_ago.strftime("%Y-%m-%dT%H:%M:%SZ"))
            self.assertIn("submodules last read 4.0h ago", self.stored(scene, old))
            self.assertTrue(self.stored(scene, old).endswith("[no command]"), "a stale walk")
            # A Git light that ran since without walking, failed or carried, leaves the record of
            # an earlier run: an hour-old walk behind a light stamped a minute ago withholds.
            hour_ago = dtcommon.utc_now() - datetime.timedelta(hours=1)
            earlier = dict(record, submodule_walked_utc=hour_ago.strftime("%Y-%m-%dT%H:%M:%SZ"))
            self.assertNotIn("[no command]", self.stored(scene, earlier), "an hour is recent")
            scene.lights["git"]["checked_utc"] = dtcommon.utc_stamp()
            scene.lights["git"]["duration_seconds"] = 10.0
            scene.publish_light_view()
            self.assertIn(
                "the Git light ran since without reading its submodules",
                self.stored(scene, earlier),
            )
            self.assertTrue(self.stored(scene, earlier).endswith("[no command]"))
            self.assertNotIn("[no command]", self.stored(scene, record), "this run's own walk")
            # The report a light publishes reads the record; the Re-check walks.
            walks: list = []
            real_walk = checks_git.submodule_local_work

            def counted_walk(*arguments: Any, **keywords: Any) -> Any:
                walks.append(arguments[0])
                return real_walk(*arguments, **keywords)

            with unittest.mock.patch.object(checks_git, "submodule_local_work", counted_walk):
                scene.publish_light_view()
                self.assertEqual(walks, [], "a report build walked the submodules")
                scene.recheck("reference-clones", path)
            self.assertEqual(walks, [path], "the Re-check did not walk live")
            # A Git light that is off publishes nothing, so nothing is read or launched.
            scene.config["git"]["enabled"] = False
            with unittest.mock.patch.object(
                dependencies, "resolve_path", side_effect=AssertionError("resolved")
            ):
                self.assertEqual(
                    resolvers_git.resolve_reference_clones(scene.status_path, scene.config), []
                )

    def test_a_deinitialized_submodules_staged_change_withholds_the_command(self) -> None:
        # `deinit --force` empties the folder but leaves the git dir, index included, under
        # `.git/modules`; what was staged there is in no work tree any status reads, and the
        # command's `rm -rf .git/modules` deletes it.
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            scene.repository("vendorlib", branch="main")
            library = os.path.join(scene.root, "origins", "vendorlib.git")
            scene.git(
                path,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                "--quiet",
                library,
                "vendor",
            )
            scene.git(path, "commit", "--quiet", "-m", "vendor")
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            vendor = os.path.join(path, "vendor")
            tracked = scene.git(vendor, "ls-files").split()[0]
            scene.git(path, "submodule", "deinit", "--quiet", "--force", "vendor")
            self.assertIn("submodule deinit", self.entry(scene)["command"], "nothing staged yet")
            scene.git(path, "-c", "protocol.file.allow=always", "submodule", "update", "--init")
            with open(os.path.join(vendor, tracked), "a") as handle:
                handle.write("staged, never committed\n")
            scene.git(vendor, "add", tracked)
            scene.git(path, "submodule", "deinit", "--quiet", "--force", "vendor")
            self.assertEqual(os.listdir(vendor), [], "the state this test is about")
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "", "removal offered over a staged change")
            self.assertIn("vendor (changes staged in its saved index)", entry["name"])
            # An index that does not read is named and withholds too.
            index = os.path.join(path, ".git", "modules", "vendor", "index")
            with open(index, "wb") as handle:
                handle.write(b"not an index")
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "")
            self.assertIn("vendor (its saved index could not be read)", entry["name"])

    def test_a_recheck_of_one_item_walks_only_that_checkout(self) -> None:
        # A one-item Re-check walked every shallow candidate, hundreds of launches each.
        repos = [
            {"path": "/r/one", "shallow": True, "reference_clone": True, "pack_bytes": 0},
            {"path": "/r/two", "shallow": True, "reference_clone": True, "pack_bytes": 0},
        ]
        walked: list = []
        recorded: list = []

        def walk(path: str, git_path: str, budget: Any = None) -> list:
            del git_path, budget
            walked.append(path)
            return []

        with (
            unittest.mock.patch.object(
                resolvers_git,
                "reference_clone_candidates",
                lambda status_path, config: ([dict(repo) for repo in repos], []),
            ),
            unittest.mock.patch.object(checks_git, "submodule_local_work", walk),
            unittest.mock.patch.object(
                resolvers_git, "record_live_walks", lambda path, walks: recorded.append(walks)
            ),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/usr/bin/git"),
        ):
            config = {"git": {"enabled": True}}
            resolvers_git.resolve_reference_clones(
                self.scene.status_path, config, live=True, live_path="/r/two"
            )
            self.assertEqual(walked, ["/r/two"])
            self.assertEqual([sorted(walks) for walks in recorded], [["/r/two"]])
            walked.clear()
            resolvers_git.resolve_reference_clones(self.scene.status_path, config, live=True)
            self.assertEqual(walked, ["/r/one", "/r/two"], "a whole-category Re-check")

    def test_a_submodules_linked_worktree_withholds_the_command(self) -> None:
        # A linked worktree's index lives in the submodule's git dir, under `worktrees/`, so
        # `rm -rf .git/modules` deletes what is staged there, deinitialized or not.
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            scene.repository("vendorlib", branch="main")
            library = os.path.join(scene.root, "origins", "vendorlib.git")
            scene.git(
                path,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                "--quiet",
                library,
                "vendor",
            )
            scene.git(path, "commit", "--quiet", "-m", "vendor")
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            vendor = os.path.join(path, "vendor")
            linked = os.path.join(scene.root, "vendor-linked")
            scene.git(vendor, "worktree", "add", "--quiet", "--detach", linked)
            tracked = scene.git(linked, "ls-files").split()[0]
            with open(os.path.join(linked, tracked), "a") as handle:
                handle.write("staged in the linked worktree\n")
            scene.git(linked, "add", tracked)
            phrase = "vendor (linked worktrees registered in its git dir)"
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "")
            self.assertIn(phrase, entry["name"])
            scene.git(path, "submodule", "deinit", "--quiet", "--force", "vendor")
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "", "deinitialized, the linked index stays")
            self.assertIn(phrase, entry["name"])

    def test_a_whole_category_recheck_shares_one_budget_under_the_apps_ceiling(self) -> None:
        # The app gives a Re-check 60 seconds, which one walk's own budget could spend alone.
        repos = [
            {"path": "/r/one", "shallow": True, "reference_clone": True, "pack_bytes": 0},
            {"path": "/r/two", "shallow": True, "reference_clone": True, "pack_bytes": 0},
        ]
        budgets: list = []

        def walk(path: str, git_path: str, budget: Any = None) -> list:
            del path, git_path
            budgets.append(budget)
            return []

        with (
            unittest.mock.patch.object(
                resolvers_git,
                "reference_clone_candidates",
                lambda status_path, config: ([dict(repo) for repo in repos], []),
            ),
            unittest.mock.patch.object(checks_git, "submodule_local_work", walk),
            unittest.mock.patch.object(resolvers_git, "record_live_walks", lambda *args: None),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/usr/bin/git"),
        ):
            resolvers_git.resolve_reference_clones(
                self.scene.status_path, {"git": {"enabled": True}}, live=True
            )
        self.assertEqual(len(budgets), 2)
        self.assertIsNotNone(budgets[0])
        self.assertIs(budgets[0], budgets[1])
        self.assertLess(budgets[0].seconds, 60.0)

    def test_a_walk_the_budget_cut_short_is_not_recorded(self) -> None:
        # Recorded, a cut walk outranked the light's complete one at every later report build.
        repos = [{"path": "/r/one", "shallow": True, "reference_clone": True, "pack_bytes": 0}]
        recorded: list = []

        def walk(path: str, git_path: str, budget: Any = None) -> list:
            del path, git_path
            budget.spent = True
            return [". ({})".format(budget.spent_phrase())]

        with (
            unittest.mock.patch.object(
                resolvers_git,
                "reference_clone_candidates",
                lambda status_path, config: ([dict(repo) for repo in repos], []),
            ),
            unittest.mock.patch.object(checks_git, "submodule_local_work", walk),
            unittest.mock.patch.object(
                resolvers_git, "record_live_walks", lambda path, walks: recorded.append(walks)
            ),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/usr/bin/git"),
        ):
            resolvers_git.resolve_reference_clones(
                self.scene.status_path, {"git": {"enabled": True}}, live=True
            )
        self.assertEqual([walks for walks in recorded if walks], [], "a cut walk was recorded")

    def test_a_cut_walk_that_found_work_is_recorded(self) -> None:
        # Not recorded, the light's older clean walk handed the command over again at the next
        # report build, over the work this one had found before its budget ran out.
        repos = [{"path": "/r/one", "shallow": True, "reference_clone": True, "pack_bytes": 0}]
        recorded: list = []

        def walk(path: str, git_path: str, budget: Any = None) -> list:
            del path, git_path
            budget.spent = True
            return ["vendor (untracked files)", ". ({})".format(budget.spent_phrase())]

        with (
            unittest.mock.patch.object(
                resolvers_git,
                "reference_clone_candidates",
                lambda status_path, config: ([dict(repo) for repo in repos], []),
            ),
            unittest.mock.patch.object(checks_git, "submodule_local_work", walk),
            unittest.mock.patch.object(
                resolvers_git, "record_live_walks", lambda path, walks: recorded.append(walks)
            ),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/usr/bin/git"),
        ):
            resolvers_git.resolve_reference_clones(
                self.scene.status_path, {"git": {"enabled": True}}, live=True
            )
        (walks,) = [walks for walks in recorded if walks]
        self.assertIn("vendor (untracked files)", walks["/r/one"]["submodule_local_work"])

    def test_an_older_walk_recorded_last_never_replaces_a_newer_veto(self) -> None:
        # Two Re-checks overlapping: the one that started first, clean, finished last and
        # replaced the later one's veto.
        now = dtcommon.utc_now()
        earlier = (now - datetime.timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        later = (now - datetime.timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        veto = ["vendor (untracked files)"]
        with self.scene.isolated() as scene:
            for first, second in (
                (
                    {"walked_utc": later, "submodule_local_work": veto},
                    {"walked_utc": earlier, "submodule_local_work": []},
                ),
                (
                    {"walked_utc": later, "submodule_local_work": veto},
                    {"walked_utc": later, "submodule_local_work": []},
                ),
                (
                    {"walked_utc": later, "submodule_local_work": []},
                    {"walked_utc": later, "submodule_local_work": veto},
                ),
            ):
                with self.subTest(first=first, second=second):
                    resolvers_git.record_live_walks(scene.status_path, {"/r/x": first})
                    resolvers_git.record_live_walks(scene.status_path, {"/r/x": second})
                    stored = resolvers_git.read_live_walks(scene.status_path)["/r/x"]
                    self.assertEqual(stored["submodule_local_work"], veto)

    def test_an_unread_walk_of_the_same_second_replaces_a_clean_one(self) -> None:
        stamp = dtcommon.utc_stamp()
        with self.scene.isolated() as scene:
            resolvers_git.record_live_walks(
                scene.status_path, {"/r/x": {"walked_utc": stamp, "submodule_local_work": []}}
            )
            resolvers_git.record_live_walks(
                scene.status_path, {"/r/x": {"walked_utc": stamp, "submodule_local_work": None}}
            )
            stored = resolvers_git.read_live_walks(scene.status_path)["/r/x"]
            self.assertIsNone(stored["submodule_local_work"])

    def test_a_recheck_of_one_checkout_keeps_another_checkouts_old_veto(self) -> None:
        # Pruned by age with every other walk, A's veto went with a Re-check of B, and the tab,
        # reading git-repos.json's older clean walk, offered `rm -rf A` again.
        old = (
            datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(hours=resolvers_git.GIT_RECORDS_FRESH_HOURS + 1)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.scene.isolated() as scene:
            resolvers_git.record_live_walks(
                scene.status_path,
                {
                    "/r/a": {
                        "walked_utc": old,
                        "submodule_local_work": ["vendor (untracked files)"],
                    },
                    "/r/c": {"walked_utc": old, "submodule_local_work": []},
                },
            )
            resolvers_git.record_live_walks(
                scene.status_path,
                {"/r/b": {"walked_utc": dtcommon.utc_stamp(), "submodule_local_work": []}},
            )
            stored = resolvers_git.read_live_walks(scene.status_path)
        self.assertEqual(stored["/r/a"]["submodule_local_work"], ["vendor (untracked files)"])
        self.assertNotIn("/r/c", stored, "an old clean walk hands nothing over and goes")

    def test_a_veto_for_a_deleted_checkout_is_dropped_and_one_on_a_missing_volume_kept(
        self,
    ) -> None:
        # A veto stayed until a newer walk of its checkout replaced it, which never comes for a
        # checkout that was deleted. A folder whose parent is also gone may be on a volume not
        # mounted now, and dropping its veto would bring an older `rm -rf` back on remount.
        with self.scene.isolated() as scene:
            kept = os.path.join(scene.root, "GitHub", "kept")
            os.makedirs(kept)
            deleted = os.path.join(scene.root, "GitHub", "deleted")
            unmounted = os.path.join(scene.root, "Volumes", "Away", "repo")
            veto = {"walked_utc": dtcommon.utc_stamp(), "submodule_local_work": ["vendor (x)"]}
            resolvers_git.record_live_walks(
                scene.status_path, {kept: veto, deleted: veto, unmounted: veto}
            )
            resolvers_git.record_live_walks(scene.status_path, {kept: veto})
            stored = resolvers_git.read_live_walks(scene.status_path)
        self.assertIn(kept, stored)
        self.assertIn(unmounted, stored)
        self.assertNotIn(deleted, stored)

    def test_a_veto_stays_when_the_checkout_does_not_stat_or_the_light_still_records_it(
        self,
    ) -> None:
        # `os.path.lexists` is False on any lstat error, EACCES included, and the light's older
        # clean walk in git-repos.json could hand its command over again when the folder came
        # back; and a record still in git-repos.json is still read by the tab.
        with self.scene.isolated() as scene:
            parent = os.path.join(scene.root, "GitHub")
            os.makedirs(parent, exist_ok=True)
            refused = os.path.join(parent, "refused")
            recorded = os.path.join(parent, "recorded")
            deleted = os.path.join(parent, "deleted")
            artifacts.publish(
                os.path.join(
                    os.path.dirname(scene.status_path), resolvers_git.GIT_RECORDS_FILENAME
                ),
                checks_git.GIT_RECORDS_SCHEMA,
                {"repos": [{"path": recorded}]},
            )
            veto = {"walked_utc": dtcommon.utc_stamp(), "submodule_local_work": ["vendor (x)"]}
            lstat = os.lstat

            def refuse(path: Any, *rest: Any, **named: Any) -> Any:
                if os.fspath(path) == refused:
                    raise PermissionError(13, "Permission denied", path)
                return lstat(path, *rest, **named)

            with unittest.mock.patch.object(resolvers_git.os, "lstat", refuse):
                resolvers_git.record_live_walks(
                    scene.status_path, {refused: veto, recorded: veto, deleted: veto}
                )
                resolvers_git.record_live_walks(scene.status_path, {})
            stored = resolvers_git.read_live_walks(scene.status_path)
        self.assertIn(refused, stored, "a checkout that does not stat is not known to be gone")
        self.assertIn(recorded, stored, "the light's record of it is still read")
        self.assertNotIn(deleted, stored)

    def test_the_deinit_names_the_checkout_as_its_work_tree(self) -> None:
        # With `core.worktree` naming an enclosing folder, `git -C A submodule deinit` cleared
        # that folder's submodule copy, untracked files included, though the walk read A.
        path = "/r/dot files/a"
        command = resolvers_git.reference_clone_command(
            {"path": path, "shallow": True, "submodule_local_work": []}
        )
        self.assertTrue(
            command.startswith(
                "git -C '/r/dot files/a' --work-tree='/r/dot files/a' "
                "submodule deinit --all --force && "
            ),
            command,
        )

    def test_a_record_from_an_older_build_says_why_it_has_no_clone(self) -> None:
        repo = {"remote_url": "https://example.invalid/o/r", "path": "/r/x"}
        self.assertEqual(resolvers_git.reference_clone_command(repo), "")
        self.assertIn("older", resolvers_git.credential_item_note(repo))

    def test_records_of_an_older_schema_list_no_reference_clone(self) -> None:
        # Their walks and URLs were written before every guard here, and their commands would
        # be composed from them.
        with self.scene.isolated() as scene:
            path = os.path.join(scene.root, "GitHub", "old")
            os.makedirs(os.path.join(path, ".git", "modules", "vendor"))
            with open(os.path.join(path, ".gitmodules"), "w") as handle:
                handle.write("[submodule]\n")
            record = {"path": path, "reference_clone": True, "shallow": True}
            for schema, listed in ((checks_git.GIT_RECORDS_SCHEMA, [path]), (1, [])):
                with self.subTest(schema=schema):
                    scene.write_artifact(
                        resolvers_git.GIT_RECORDS_FILENAME, schema, {"repos": [record]}
                    )
                    candidates, _ = resolvers_git.reference_clone_candidates(scene.status_path, {})
                    self.assertEqual([each["path"] for each in candidates], listed)

    def test_a_future_or_unreadable_walk_stamp_is_not_trusted(self) -> None:
        later = (dtcommon.utc_now() + datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        now = dtcommon.utc_stamp()
        repo: Dict[str, Any] = {"submodule_local_work": [], "submodule_walked_utc": now}
        future = {"walked_utc": later, "submodule_local_work": ["vendor (untracked files)"]}
        reason = resolvers_git.newest_stored_walk(repo, future, (-1.0, 0.0))
        self.assertEqual((reason, repo["submodule_local_work"]), ("", []), "a future walk won")
        ahead: Dict[str, Any] = {"submodule_local_work": [], "submodule_walked_utc": later}
        self.assertEqual(
            resolvers_git.newest_stored_walk(ahead, None, (-1.0, 0.0)),
            resolvers_git.UNWALKED_REASON,
            "a record stamped in the future read as recent",
        )
        with self.scene.isolated() as scene:
            scene.write_artifact(
                resolvers_git.SUBMODULE_WALKS_FILENAME,
                resolvers_git.SUBMODULE_WALKS_SCHEMA,
                {
                    "walks": {
                        "/r/garbled": {"walked_utc": "not a stamp", "submodule_local_work": []},
                        "/r/future": {"walked_utc": later, "submodule_local_work": []},
                    }
                },
            )
            resolvers_git.record_live_walks(
                scene.status_path, {"/r/new": {"walked_utc": now, "submodule_local_work": []}}
            )
            self.assertEqual(sorted(resolvers_git.read_live_walks(scene.status_path)), ["/r/new"])

    def test_an_edit_no_status_shows_withholds_the_command(self) -> None:
        # skip-worktree and assume-unchanged tell `git status` not to look at a file, so an
        # edit to it shows nowhere, and `deinit --force` deletes it.
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            scene.repository("vendorlib", branch="main")
            library = os.path.join(scene.root, "origins", "vendorlib.git")
            scene.git(
                path,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                "--quiet",
                library,
                "vendor",
            )
            scene.git(path, "commit", "--quiet", "-m", "vendor")
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            vendor = os.path.join(path, "vendor")
            tracked = scene.git(vendor, "ls-files").split()[0]
            self.assertIn("submodule deinit", self.entry(scene)["command"], "nothing held yet")
            for flag in ("--skip-worktree", "--assume-unchanged"):
                with self.subTest(flag=flag):
                    scene.git(vendor, "update-index", flag, tracked)
                    with open(os.path.join(vendor, tracked), "a") as handle:
                        handle.write("edited, never committed\n")
                    self.assertEqual(scene.git(vendor, "status", "--porcelain"), "")
                    entry = self.entry(scene)
                    self.assertEqual(entry["command"], "", "removal offered over a hidden edit")
                    self.assertIn(
                        "vendor (paths marked skip-worktree or assume-unchanged)", entry["name"]
                    )
                    scene.git(vendor, "update-index", flag.replace("--", "--no-"), tracked)
                    scene.git(vendor, "checkout", "--quiet", "--", tracked)

    def test_a_moved_pointer_with_modified_content_withholds_the_command(self) -> None:
        # `SCM.`: the submodule's checked-out commit is pushed, so no ref check finds it, and
        # its content is modified, which `deinit --force` deletes. Read as a dirty path only,
        # it handed over the command.
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            scene.repository("vendorlib", branch="main")
            library = os.path.join(scene.root, "origins", "vendorlib.git")
            scene.git(
                path,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "add",
                "--quiet",
                library,
                "vendor",
            )
            scene.git(path, "commit", "--quiet", "-m", "vendor")
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            vendor = os.path.join(path, "vendor")
            with open(os.path.join(vendor, "TRACKED"), "w") as handle:
                handle.write("pushed\n")
            scene.git(vendor, "add", "TRACKED")
            scene.git(vendor, "commit", "--quiet", "-m", "pushed")
            scene.git(vendor, "push", "--quiet", "origin", "HEAD:main")
            (row,) = resolvers_git.resolve_reference_clones(
                scene.status_path, scene.config, live=True
            )
            (entry,) = row["items"]
            self.assertEqual(entry["command"], "", "a moved pointer is the parent's change")
            with open(os.path.join(vendor, "TRACKED"), "w") as handle:
                handle.write("edited, never committed\n")
            status = scene.git(path, "status", "--porcelain=v2")
            self.assertIn(" SCM. ", status, "the state this test is about")
            (row,) = resolvers_git.resolve_reference_clones(
                scene.status_path, scene.config, live=True
            )
            (entry,) = row["items"]
            self.assertEqual(entry["command"], "", "removal offered over modified content")
            self.assertIn(
                "vendor (a checked-out commit other than the recorded one, modified content)",
                entry["name"],
            )
            # The same with the pointer committed, `S.M.`, and with `.gitmodules`-style ignore
            # set, which hides the submodule from a plain `git status`.
            scene.git(path, "add", "vendor")
            scene.git(path, "commit", "--quiet", "-m", "move vendor")
            scene.git(path, "config", "submodule.vendor.ignore", "all")
            self.assertNotIn("vendor", scene.git(path, "status", "--porcelain=v2"))
            (row,) = resolvers_git.resolve_reference_clones(
                scene.status_path, scene.config, live=True
            )
            (entry,) = row["items"]
            self.assertEqual(entry["command"], "", "an ignore setting hid modified content")
            self.assertIn("vendor (modified content)", entry["name"])
            # Restored, the command comes back: the rule withholds only for something held.
            with open(os.path.join(vendor, "TRACKED"), "w") as handle:
                handle.write("pushed\n")
            (row,) = resolvers_git.resolve_reference_clones(
                scene.status_path, scene.config, live=True
            )
            (entry,) = row["items"]
            self.assertIn("submodule deinit --all --force", entry["command"])

    def entry(self, scene: recheck_scenes.Scene) -> Dict[str, Any]:
        (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config, live=True)
        (found,) = row["items"]
        return dict(found)

    def test_every_submodule_is_read_on_its_own_recursively(self) -> None:
        # What `deinit --all --force` and `rm -rf .git/modules` delete that the parent's own
        # status cannot see: a nested submodule's content behind its `ignore = all`, ignored
        # files, and files in the folder of a submodule that is not initialized.
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            allow = ("-c", "protocol.file.allow=always")
            scene.repository("deplib", branch="main")
            library = scene.repository("vendorlib", branch="main")
            scene.git(
                library,
                *allow,
                "submodule",
                "add",
                "--quiet",
                os.path.join(scene.root, "origins", "deplib.git"),
                "deps",
            )
            scene.git(library, "config", "-f", ".gitmodules", "submodule.deps.ignore", "all")
            scene.git(library, "add", ".gitmodules")
            scene.git(library, "commit", "--quiet", "-m", "deps, ignored")
            scene.git(library, "push", "--quiet", "origin", "main")
            scene.git(
                path,
                *allow,
                "submodule",
                "add",
                "--quiet",
                os.path.join(scene.root, "origins", "vendorlib.git"),
                "vendor",
            )
            scene.git(path, *allow, "submodule", "update", "--quiet", "--init", "--recursive")
            scene.git(path, "commit", "--quiet", "-m", "vendor")
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            self.assertIn("submodule deinit", self.entry(scene)["command"], "nothing held yet")

            nested = os.path.join(path, "vendor", "deps", "README")
            with open(nested, "w") as handle:
                handle.write("edited\n")
            self.assertNotIn("vendor", scene.git(path, "status", "--porcelain=v2"))
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "", "a nested ignore setting hid modified content")
            self.assertIn("vendor/deps (modified content)", entry["name"])
            scene.git(os.path.join(path, "vendor", "deps"), "checkout", "--quiet", "README")

            exclude = scene.git(
                os.path.join(path, "vendor"), "rev-parse", "--git-path", "info/exclude"
            )
            exclude = os.path.join(path, "vendor", exclude.strip())
            os.makedirs(os.path.dirname(exclude), exist_ok=True)
            with open(exclude, "a") as handle:
                handle.write("build/\n")
            os.makedirs(os.path.join(path, "vendor", "build"))
            with open(os.path.join(path, "vendor", "build", "out.o"), "w") as handle:
                handle.write("built here\n")
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "", "ignored files are deleted too")
            self.assertIn("vendor (ignored files)", entry["name"])
            shutil.rmtree(os.path.join(path, "vendor", "build"))
            self.assertIn("submodule deinit", self.entry(scene)["command"], "restored")

            scene.git(path, "submodule", "deinit", "--quiet", "--force", "vendor")
            self.assertEqual(os.listdir(os.path.join(path, "vendor")), [])
            self.assertIn("submodule deinit", self.entry(scene)["command"], "an empty folder")
            with open(os.path.join(path, "vendor", "notes.txt"), "w") as handle:
                handle.write("mine\n")
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "", "files in a folder that is not initialized")
            self.assertIn("vendor (files in its folder, which is not initialized)", entry["name"])

    def test_a_submodule_whose_git_dir_is_in_its_folder_withholds_the_command(self) -> None:
        # `deinit` moves a `.git` directory under `.git/modules`, and the command's `rm -rf`
        # then deletes it with commits that exist nowhere else.
        with self.scene.isolated() as scene:
            path = self.shallow_clone(scene, "osquery")
            scene.repository("vendorlib", branch="main")
            scene.git(
                scene.root,
                "clone",
                "--quiet",
                os.path.join(scene.root, "origins", "vendorlib.git"),
                os.path.join(path, "embedded"),
            )
            scene.git(path, "add", "embedded")
            scene.git(path, "commit", "--quiet", "-m", "embedded")
            os.makedirs(os.path.join(path, ".git", "modules", "unrelated", "objects"))
            with open(os.path.join(path, ".git", "modules", "unrelated", "HEAD"), "w") as handle:
                handle.write("ref: refs/heads/main\n")
            with open(os.path.join(path, ".gitmodules"), "w") as handle:
                handle.write('[submodule "embedded"]\n\tpath = embedded\n')
            self.listed_as(scene, path)
            scene.config["git"]["reference_clone_floor_mb"] = 1024
            entry = self.entry(scene)
            self.assertEqual(entry["command"], "")
            self.assertIn(
                "embedded (its git dir inside its folder, not under .git/modules)", entry["name"]
            )

    def test_a_recheck_clears_a_checkout_made_shallow_since_the_light(self) -> None:
        with self.scene.isolated() as scene:
            path = scene.repository("kernel", branch="main")
            with open(os.path.join(path, ".git", "objects", "pack", "big.pack"), "wb") as handle:
                handle.write(b"\0" * 2 * MEGABYTE)
            scene.write_artifact(
                resolvers_git.GIT_RECORDS_FILENAME,
                checks_git.GIT_RECORDS_SCHEMA,
                {"repos": [self.inspect(path, MEGABYTE)]},
            )
            scene.config["git"]["reference_clone_floor_mb"] = 1
            scene.publish_light_view()
            self.assertEqual(len(scene.rows("reference-clones")), 1)
            # What `git clone --depth 1` or `fetch --depth 1` leaves: the boundary commit listed.
            head = scene.git(path, "rev-parse", "HEAD").strip()
            with open(os.path.join(path, ".git", "shallow"), "w") as handle:
                handle.write(head + "\n")
            code, outcome, output = scene.recheck("reference-clones", path)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertEqual(scene.rows("reference-clones"), [])


class RemoveFromDiskReadsEverySubmodule(unittest.TestCase):
    """Settings → Repositories' *Remove from disk*, `rm -rf <checkout>`, on a checkout with
    submodule history: it deletes every submodule's working tree and `.git/modules`, so it is
    handed over only when the same walk that guards the shallow command found nothing."""

    def setUp(self) -> None:
        self.scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-remove-"))
        self.addCleanup(shutil.rmtree, self.scene.root, True)

    def checkout(self, scene: recheck_scenes.Scene) -> str:
        """A full clone, every commit pushed, with one submodule."""
        path = scene.repository("project", branch="main")
        library = scene.repository("vendorlib", branch="main")
        scene.git(
            path,
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            "--quiet",
            os.path.join(scene.root, "origins", "vendorlib.git"),
            "vendor",
        )
        scene.git(path, "commit", "--quiet", "-m", "vendor")
        scene.git(path, "push", "--quiet", "origin", "main")
        del library
        return path

    def inspect(self, path: str) -> Dict[str, Any]:
        _, _, record = checks_git.inspect_repo(path, False, recheck_scenes.GIT)
        return record

    def test_an_ignored_file_or_hidden_edit_in_a_submodule_withholds_rm_rf(self) -> None:
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            clean = self.inspect(path)
            self.assertEqual(clean["local_work"], checks_git.LOCAL_WORK_NONE)
            self.assertEqual(clean["removal_command"], "rm -rf " + path)
            vendor = os.path.join(path, "vendor")
            exclude = os.path.join(path, ".git", "modules", "vendor", "info", "exclude")
            os.makedirs(os.path.dirname(exclude), exist_ok=True)
            with open(exclude, "a") as handle:
                handle.write("secret/\n")
            os.makedirs(os.path.join(vendor, "secret"))
            with open(os.path.join(vendor, "secret", "key"), "w") as handle:
                handle.write("only here\n")
            self.assertEqual(scene.git(path, "status", "--porcelain=v2"), "", "the state")
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over an ignored file")
            self.assertIn("vendor (ignored files)", " ".join(record["local_work_detail"]))
            shutil.rmtree(os.path.join(vendor, "secret"))
            tracked = scene.git(vendor, "ls-files").split()[0]
            scene.git(vendor, "update-index", "--skip-worktree", tracked)
            with open(os.path.join(vendor, tracked), "a") as handle:
                handle.write("hidden edit\n")
            self.assertEqual(self.inspect(path)["removal_command"], "", "over a hidden edit")

    def test_a_checkout_with_local_work_of_its_own_is_not_walked_and_not_removed(self) -> None:
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            with open(os.path.join(path, "notes.txt"), "w") as handle:
                handle.write("mine\n")
            with unittest.mock.patch.object(
                checks_git, "submodule_local_work", side_effect=AssertionError("walked")
            ):
                record = self.inspect(path)
            self.assertNotEqual(record["local_work"], checks_git.LOCAL_WORK_NONE)
            self.assertEqual(record["removal_command"], "")

    def test_a_recheck_does_not_walk_and_hands_over_no_removal(self) -> None:
        # A Re-check's record is not where the Repositories tab reads the command from, and a
        # walk per Re-check was hundreds of launches dropped on the floor.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            with unittest.mock.patch.object(
                checks_git, "submodule_local_work", side_effect=AssertionError("walked")
            ):
                record = checks_git.reinspect(path, recheck_scenes.GIT, scene.config)
            self.assertEqual(record["removal_command"], "")

    def test_a_checkout_without_submodules_is_never_walked(self) -> None:
        with self.scene.isolated() as scene:
            path = scene.repository("plain", branch="main")
            with unittest.mock.patch.object(
                checks_git, "submodule_local_work", side_effect=AssertionError("walked")
            ):
                self.assertEqual(self.inspect(path)["removal_command"], "rm -rf " + path)

    def test_submodule_history_outside_gitmodules_is_walked(self) -> None:
        # The walk ran only for `.gitmodules` *and* `.git/modules`, and `rm -rf` deletes an
        # embedded repository's own `.git`, or a removed submodule's git dir, all the same.
        with self.scene.isolated() as scene:
            path = scene.repository("embedding", branch="main")
            inner = os.path.join(path, "vendor")
            scene.git(path, "init", "--quiet", inner)
            with open(os.path.join(inner, "a.txt"), "w") as handle:
                handle.write("only here\n")
            scene.git(inner, "add", "a.txt")
            scene.git(inner, "commit", "--quiet", "-m", "embedded")
            scene.git(path, "add", "vendor")
            scene.git(path, "commit", "--quiet", "-m", "embedded repository")
            scene.git(path, "push", "--quiet", "origin", "main")
            self.assertFalse(os.path.exists(os.path.join(path, ".gitmodules")))
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over an embedded repository")
            self.assertIn(
                "vendor (its git dir inside its folder", " ".join(record["local_work_detail"])
            )
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            with open(os.path.join(vendor, "b.txt"), "w") as handle:
                handle.write("never pushed\n")
            scene.git(vendor, "add", "b.txt")
            scene.git(vendor, "commit", "--quiet", "-m", "local")
            scene.git(path, "rm", "--quiet", "-f", "vendor")
            if os.path.exists(os.path.join(path, ".gitmodules")):
                scene.git(path, "rm", "--quiet", "-f", ".gitmodules")
            scene.git(path, "commit", "--quiet", "-m", "submodule removed")
            scene.git(path, "push", "--quiet", "origin", "main")
            self.assertTrue(os.path.isdir(os.path.join(path, ".git", "modules", "vendor")))
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over a retired git dir")
            self.assertIn(
                "1 commit no remote-tracking ref reaches", " ".join(record["local_work_detail"])
            )

    def test_an_index_that_does_not_list_withholds_the_removal(self) -> None:
        # Whether any gitlink is listed is what decides the walk; unread is not "none".
        with self.scene.isolated() as scene:
            path = scene.repository("plain", branch="main")
            real = checks_git.git

            def failing(repo_path: str, arguments: List[str], *rest: Any, **keywords: Any) -> Any:
                if "ls-files" in arguments:
                    return 128, "", "fatal: index file corrupt"
                return real(repo_path, arguments, *rest, **keywords)

            with unittest.mock.patch.object(checks_git, "git", failing):
                record = self.inspect(path)
            self.assertEqual(record["removal_command"], "")
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)

    def test_a_paused_rebase_in_a_submodule_withholds_the_removal(self) -> None:
        # `rebase --autostash` keeps the edit in `rebase-merge/autostash`, which no ref, reflog
        # or status reaches: the walk read the submodule as clean.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            tracked = scene.git(vendor, "ls-files").split()[0]
            with open(os.path.join(vendor, tracked), "a") as handle:
                handle.write("the only copy\n")
            with unittest.mock.patch.dict(os.environ, {"GIT_SEQUENCE_EDITOR": "echo break >"}):
                scene.git(vendor, "rebase", "--quiet", "-i", "--autostash", "HEAD")
            self.assertEqual(scene.git(vendor, "status", "--porcelain"), "", "the state")
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over a paused rebase")
            self.assertIn("vendor (a rebase in progress)", " ".join(record["local_work_detail"]))

    def test_the_checkouts_own_paused_rebase_is_named(self) -> None:
        with self.scene.isolated() as scene:
            path = scene.repository("plain", branch="main")
            tracked = scene.git(path, "ls-files").split()[0]
            with open(os.path.join(path, tracked), "a") as handle:
                handle.write("the only copy\n")
            with unittest.mock.patch.dict(os.environ, {"GIT_SEQUENCE_EDITOR": "echo break >"}):
                scene.git(path, "rebase", "--quiet", "-i", "--autostash", "HEAD")
            record = self.inspect(path)
            self.assertIn("a rebase in progress", record["local_work_detail"])
            self.assertNotEqual(record["local_work"], checks_git.LOCAL_WORK_NONE)

    def test_a_walk_that_read_nothing_is_unknown_not_work(self) -> None:
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            for unread in (
                ["vendor (its status could not be read)"],
                [
                    ". (the walk stopped at its budget of 1 git launches or 60s, before every "
                    "submodule was read)"
                ],
            ):
                with (
                    self.subTest(unread=unread),
                    unittest.mock.patch.object(
                        checks_git, "submodule_local_work", return_value=unread
                    ),
                ):
                    record = self.inspect(path)
                self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)
            with unittest.mock.patch.object(
                checks_git,
                "submodule_local_work",
                return_value=["vendor (its status could not be read, ignored files)"],
            ):
                record = self.inspect(path)
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_SUBMODULES)

    def test_a_withheld_removal_is_local_work_to_every_reader(self) -> None:
        # The duplicate-recipe row read `local_work == "none"` and handed over `mv` to the
        # Trash for the checkout whose `rm -rf` the walk had just withheld.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            exclude = os.path.join(path, ".git", "modules", "vendor", "info", "exclude")
            with open(exclude, "a") as handle:
                handle.write("secret/\n")
            os.makedirs(os.path.join(vendor, "secret"))
            with open(os.path.join(vendor, "secret", "key"), "w") as handle:
                handle.write("only here\n")
            record = dict(self.inspect(path), name="project")
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_SUBMODULES)
            self.assertFalse(checks_git.reproducible_duplicate(record, {"project"}))
            self.assertEqual(resolvers_git.describe_uncommitted(record), "work in submodules")
            rechecked = dict(checks_git.reinspect(path, recheck_scenes.GIT, scene.config))
            rechecked["name"] = "project"
            self.assertEqual(rechecked["local_work"], checks_git.LOCAL_WORK_UNKNOWN)
            self.assertFalse(checks_git.reproducible_duplicate(rechecked, {"project"}))

    def test_a_deleted_or_replaced_submodule_folder_is_a_change(self) -> None:
        # `.D` and `.T` in porcelain v2: the pointer is the recorded one, the folder is not.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            shutil.rmtree(vendor)
            record = self.inspect(path)
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNCOMMITTED, "deleted")
            self.assertEqual(record["removal_command"], "")
            with open(vendor, "w") as handle:
                handle.write("a file where the submodule was\n")
            record = self.inspect(path)
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNCOMMITTED, "replaced")
            self.assertEqual(record["removal_command"], "")

    def test_a_submodule_reads_its_own_folder_whatever_its_core_worktree_names(self) -> None:
        # `core.worktree` in the submodule's git dir pointed its status at a clean copy
        # elsewhere, and `deinit --force` deleted the untracked file in the folder itself.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            elsewhere = os.path.join(scene.root, "elsewhere")
            shutil.copytree(vendor, elsewhere, ignore=shutil.ignore_patterns(".git"))
            git_dir = os.path.join(path, ".git", "modules", "vendor")
            scene.git(git_dir, "--git-dir=" + git_dir, "config", "core.worktree", elsewhere)
            with open(os.path.join(vendor, "only-here.txt"), "w") as handle:
                handle.write("never committed\n")
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over an untracked file")
            self.assertIn("vendor (untracked files)", " ".join(record["local_work_detail"]))

    def test_a_submodule_index_is_listed_from_its_own_folder_whatever_core_worktree_names(
        self,
    ) -> None:
        # `core.worktree` in the submodule's git dir named the parent checkout: its `ls-files`,
        # run from its folder, then listed the parent's index below that folder, nothing, so a
        # file marked assume-unchanged and edited there was not named and `rm -rf` was offered.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            git_dir = os.path.join(path, ".git", "modules", "vendor")
            pinned = ("--git-dir=" + git_dir, "--work-tree=" + vendor)
            tracked = scene.git(vendor, *pinned, "ls-files").split("\n")[0]
            self.assertTrue(tracked)
            scene.git(vendor, *pinned, "update-index", "--assume-unchanged", tracked)
            with open(os.path.join(vendor, tracked), "a") as handle:
                handle.write("an edit no status shows\n")
            scene.git(git_dir, "--git-dir=" + git_dir, "config", "core.worktree", path)
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over a hidden edit")
            self.assertIn(
                "paths marked skip-worktree or assume-unchanged",
                " ".join(record["local_work_detail"]),
            )

    def test_the_checkout_reads_its_own_folder_whatever_its_core_worktree_names(self) -> None:
        # `core.worktree` in the checkout's own git dir pointed its status at a clean copy
        # elsewhere, so it read `none`, and `rm -rf` deleted the untracked file in the checkout.
        with self.scene.isolated() as scene:
            path = scene.repository("plain", branch="main")
            elsewhere = os.path.join(scene.root, "elsewhere-checkout")
            shutil.copytree(path, elsewhere, ignore=shutil.ignore_patterns(".git"))
            scene.git(path, "config", "core.worktree", elsewhere)
            with open(os.path.join(path, "only-here.txt"), "w") as handle:
                handle.write("never committed\n")
            record = self.inspect(path)
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNCOMMITTED)
            self.assertEqual(record["dirty_count"], 1)

    def test_a_file_differing_only_in_case_is_read_whatever_core_ignorecase_says(self) -> None:
        # A stale `core.ignorecase=true` on a case-sensitive volume hid an untracked `README`
        # beside the tracked `Readme`, and the walk read the submodule clean. Here, on this
        # Mac's volume, a tracked file renamed by case alone stands in for it: read with
        # `core.ignorecase=false` it is a deleted file and an untracked one, never clean.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            git_dir = os.path.join(path, ".git", "modules", "vendor")
            pinned = ("--git-dir=" + git_dir, "--work-tree=" + vendor)
            tracked = scene.git(vendor, *pinned, "ls-files").split("\n")[0]
            os.rename(os.path.join(vendor, tracked), os.path.join(vendor, tracked.swapcase()))
            scene.git(git_dir, "--git-dir=" + git_dir, "config", "core.ignorecase", "true")
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over a renamed file")
            self.assertIn("vendor (", " ".join(record["local_work_detail"]))
            # And the checkout's own status, by the same rename at the top.
            top = scene.git(path, "ls-files").split("\n")[0]
            self.assertNotEqual(top, "vendor")
            os.rename(os.path.join(path, top), os.path.join(path, top.swapcase()))
            scene.git(path, "config", "core.ignorecase", "true")
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over a renamed file")
            if checks_git.case_insensitive_volume(path):
                # One file under two names: no uncommitted path, as `git status` there says,
                # and named where the removal is withheld.
                note = checks_git.CASE_TWINS_NOTE.format("1 path")
                self.assertEqual(record["dirty_count"], 0)
                self.assertIn(note, record["local_work_detail"])
            else:
                self.assertGreater(record["dirty_count"], 0)

    def test_a_linked_worktree_of_the_checkout_withholds_the_removal(self) -> None:
        # `rm -rf` of the main checkout deletes `.git/worktrees/<name>`: the linked worktree's
        # index, HEAD and any paused merge's autostash, none of which its own status reaches.
        with self.scene.isolated() as scene:
            path = scene.repository("plain", branch="main")
            linked = os.path.join(scene.root, "linked")
            scene.git(path, "worktree", "add", "--quiet", "-b", "side", linked)
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "")
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)
            detail = " ".join(record["local_work_detail"])
            self.assertIn("linked worktrees registered in its git dir", detail)
            self.assertIn("git worktree prune", detail)
            rechecked = dict(checks_git.reinspect(path, recheck_scenes.GIT, scene.config))
            rechecked["name"] = "plain"
            self.assertFalse(checks_git.reproducible_duplicate(rechecked, {"plain"}))

    def test_a_bisect_in_progress_is_named(self) -> None:
        with self.scene.isolated() as scene:
            path = scene.repository("plain", branch="main")
            scene.git(path, "bisect", "start")
            record = self.inspect(path)
            self.assertIn("a bisect in progress", record["local_work_detail"])
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)

    def test_a_hidden_edit_in_the_checkout_itself_withholds_the_removal(self) -> None:
        # An edit to a skip-worktree or assume-unchanged path is in no status, so the checkout
        # read as clean and `rm -rf` deleted it.
        for flag in ("--skip-worktree", "--assume-unchanged"):
            with self.subTest(flag=flag), self.scene.isolated() as scene:
                path = scene.repository("plain" + flag, branch="main")
                tracked = scene.git(path, "ls-files").split()[0]
                scene.git(path, "update-index", flag, tracked)
                with open(os.path.join(path, tracked), "a") as handle:
                    handle.write("hidden edit\n")
                self.assertEqual(scene.git(path, "status", "--porcelain"), "", "the state")
                record = self.inspect(path)
                self.assertEqual(record["removal_command"], "")
                self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)
                self.assertIn(
                    "paths marked skip-worktree or assume-unchanged", record["local_work_detail"]
                )

    def test_a_retired_git_dir_that_does_not_read_withholds_the_removal(self) -> None:
        # `os.walk` skips a folder it cannot list, and a git dir missing its objects was not
        # recognized as one: both left the walk clean over history `rm -rf` deletes.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            scene.git(path, "rm", "--quiet", "-f", "vendor")
            if os.path.exists(os.path.join(path, ".gitmodules")):
                scene.git(path, "rm", "--quiet", "-f", ".gitmodules")
            scene.git(path, "commit", "--quiet", "-m", "submodule removed")
            scene.git(path, "push", "--quiet", "origin", "main")
            retired = os.path.join(path, ".git", "modules", "vendor")
            self.assertEqual(self.inspect(path)["removal_command"], "rm -rf " + path)
            os.chmod(retired, 0)
            try:
                record = self.inspect(path)
            finally:
                os.chmod(retired, 0o755)
            self.assertEqual(record["removal_command"], "", "over an unlistable git dir")
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)
            shutil.rmtree(os.path.join(retired, "objects"))
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "over a git dir missing objects")
            self.assertIn(
                "vendor (its damaged git dir could not be read)",
                " ".join(record["local_work_detail"]),
            )

    def test_a_retired_submodule_whose_folder_still_has_files_withholds_the_removal(self) -> None:
        # The gitlink was removed and its folder kept, ignored: the walk read only its git dir,
        # and `rm -rf` deleted the edit in the folder `core.worktree` still names.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            scene.git(path, "rm", "--quiet", "--cached", "vendor")
            scene.git(path, "rm", "--quiet", "-f", ".gitmodules")
            with open(os.path.join(path, ".gitignore"), "w") as handle:
                handle.write("vendor/\n")
            scene.git(path, "add", ".gitignore")
            scene.git(path, "commit", "--quiet", "-m", "submodule retired, folder kept")
            scene.git(path, "push", "--quiet", "origin", "main")
            vendor = os.path.join(path, "vendor")
            tracked = scene.git(vendor, "ls-files").split()[0]
            with open(os.path.join(vendor, tracked), "a") as handle:
                handle.write("the only copy\n")
            self.assertEqual(scene.git(path, "status", "--porcelain"), "", "the state")
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "", "rm -rf over the retired folder")
            self.assertIn("vendor (files in its work tree", " ".join(record["local_work_detail"]))

    def test_a_linked_worktree_listing_a_submodule_withholds_its_removal(self) -> None:
        # `git worktree remove` empties a never-initialized submodule folder with whatever was
        # put in it, and the linked worktree was never walked.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            linked = os.path.join(scene.root, "linked")
            scene.git(path, "worktree", "add", "--quiet", "-b", "side", linked)
            os.makedirs(os.path.join(linked, "vendor"), exist_ok=True)
            with open(os.path.join(linked, "vendor", "notes.txt"), "w") as handle:
                handle.write("only here\n")
            record = self.inspect(linked)
            self.assertEqual(record["removal_command"], "")
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)

    def test_a_paused_operation_withholds_the_removal(self) -> None:
        # Named and `unknown`, and still `rm -rf`, which deletes a paused autostash.
        with self.scene.isolated() as scene:
            path = scene.repository("plain", branch="main")
            scene.git(path, "bisect", "start")
            self.assertEqual(self.inspect(path)["removal_command"], "")

    def test_a_submodule_set_to_ignore_all_still_counts_its_content(self) -> None:
        # `submodule.<name>.ignore=all` hid the modified content from the light's status.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            scene.git(path, "config", "-f", ".gitmodules", "submodule.vendor.ignore", "all")
            scene.git(path, "commit", "--quiet", "-am", "ignore all")
            scene.git(path, "push", "--quiet", "origin", "main")
            vendor = os.path.join(path, "vendor")
            tracked = scene.git(vendor, "ls-files").split()[0]
            with open(os.path.join(vendor, tracked), "a") as handle:
                handle.write("edit\n")
            record = self.inspect(path)
            # Read by the walk, whose own status in the submodule no `ignore` setting reaches.
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_SUBMODULES)
            self.assertEqual(record["removal_command"], "")
            self.assertIn("vendor (modified content)", " ".join(record["local_work_detail"]))

    def test_a_withheld_removal_walks_nothing(self) -> None:
        # A paused operation or a linked worktree already withholds the removal.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            scene.git(path, "bisect", "start")
            with unittest.mock.patch.object(
                checks_git, "submodule_local_work", side_effect=AssertionError("walked")
            ):
                record = self.inspect(path)
            self.assertEqual(record["removal_command"], "")

    def test_a_walked_checkouts_index_is_listed_once(self) -> None:
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            real = checks_git.git
            listed: List[str] = []

            def counting(repo_path: str, arguments: List[str], *rest: Any, **keywords: Any) -> Any:
                if "ls-files" in arguments and repo_path == path:
                    listed.append(repo_path)
                return real(repo_path, arguments, *rest, **keywords)

            with unittest.mock.patch.object(checks_git, "git", counting):
                record = self.inspect(path)
            self.assertEqual(record["removal_command"], "rm -rf " + path)
            self.assertEqual(len(listed), 1)

    def test_a_former_submodule_path_now_holding_the_checkouts_own_files_is_not_work(self) -> None:
        # The parent tracks files where the submodule was; its retired git dir still names the
        # folder, and those files are the parent's, which its own status reads.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            scene.git(path, "rm", "--quiet", "-f", "vendor")
            scene.git(path, "rm", "--quiet", "-f", ".gitmodules")
            os.makedirs(os.path.join(path, "vendor"))
            with open(os.path.join(path, "vendor", "own.txt"), "w") as handle:
                handle.write("the parent's\n")
            scene.git(path, "add", "vendor/own.txt")
            scene.git(path, "commit", "--quiet", "-m", "vendor is ours now")
            scene.git(path, "push", "--quiet", "origin", "main")
            self.assertEqual(self.inspect(path)["removal_command"], "rm -rf " + path)

    def test_a_folder_git_cannot_open_is_never_read_as_nothing_there(self) -> None:
        # git status warns "could not open directory", exits 0 and leaves the folder out.
        with self.scene.isolated() as scene:
            project = self.checkout(scene)
            # A checkout with no submodules is never walked: its own status is all there is,
            # and `local_work` is what the row shows beside the command and what the duplicate
            # row's move is decided by.
            plain = scene.repository("plain", branch="main")
            self.assertEqual(self.inspect(plain)["local_work"], checks_git.LOCAL_WORK_NONE)
            for where, checkout in (
                (plain, plain),
                (project, project),
                (os.path.join(project, "vendor"), project),
            ):
                with self.subTest(where=os.path.relpath(where, scene.root)):
                    private = os.path.join(where, "private")
                    os.makedirs(private)
                    with open(os.path.join(private, "only-here.txt"), "w") as handle:
                        handle.write("only here\n")
                    os.chmod(private, 0)
                    try:
                        record = self.inspect(checkout)
                        # The Re-check's walk runs no `tree_status` first.
                        walked = checks_git.submodule_local_work(checkout, recheck_scenes.GIT)
                    finally:
                        os.chmod(private, 0o755)
                    if checkout != plain:
                        self.assertNotEqual(walked, [])
                    self.assertNotEqual(record["local_work"], checks_git.LOCAL_WORK_NONE)
                    if checkout != plain:
                        self.assertEqual(record["removal_command"], "")
                    shutil.rmtree(private)

    def test_a_branch_in_a_refs_folder_git_cannot_open_withholds_rm_rf(self) -> None:
        # rev-list passes over a refs folder it cannot open with no warning and exit 0.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            for git_dir in (
                os.path.join(path, ".git"),
                os.path.join(path, ".git", "modules", "vendor"),
            ):
                with self.subTest(git_dir=os.path.relpath(git_dir, path)):
                    folder = os.path.join(git_dir, "refs", "heads", "hidden")
                    os.makedirs(folder)
                    os.chmod(folder, 0)
                    try:
                        record = self.inspect(path)
                    finally:
                        os.chmod(folder, 0o755)
                        os.rmdir(folder)
                    self.assertEqual(record["removal_command"], "")

    def test_a_ref_or_reflog_file_that_does_not_open_is_unread(self) -> None:
        # `rev-list --reflog` and `--branches` pass over a reflog or ref file they cannot open
        # with exit 0 (a reviewer's reproduction), so a commit only that file reaches read as
        # none. Each file is opened here; a refusal is simulated rather than made on disk.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            git_dir = os.path.join(path, ".git")
            scene.git(path, "pack-refs", "--all")
            opener = os.open
            for refused in (
                os.path.join(git_dir, "logs", "HEAD"),
                os.path.join(git_dir, "logs", "refs", "heads", "main"),
                os.path.join(git_dir, "packed-refs"),
            ):
                with self.subTest(refused=os.path.relpath(refused, git_dir)):
                    self.assertTrue(os.path.isfile(refused))

                    def refuse(name: Any, *rest: Any, refused: str = refused, **named: Any) -> int:
                        if os.fspath(name) == refused:
                            raise PermissionError(13, "Permission denied", refused)
                        return opener(name, *rest, **named)

                    with unittest.mock.patch.object(checks_git.os, "open", refuse):
                        self.assertTrue(checks_git.refs_unreadable(git_dir))
            self.assertFalse(checks_git.refs_unreadable(git_dir))

    def test_a_mode_change_in_a_submodule_set_to_ignore_modes_withholds_rm_rf(self) -> None:
        # `core.fileMode=false` in the submodule's own config read a 0644 to 0755 change as
        # clean, and `rm -rf` was handed over.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            vendor = os.path.join(path, "vendor")
            scene.git(vendor, "config", "core.fileMode", "false")
            [tracked] = [name for name in sorted(os.listdir(vendor)) if name != ".git"][:1]
            os.chmod(os.path.join(vendor, tracked), 0o755)
            record = self.inspect(path)
            self.assertEqual(record["removal_command"], "")
            self.assertIn("vendor (modified content)", " ".join(record["local_work_detail"]))

    def test_a_walk_the_budget_cut_short_says_it_did_not_finish(self) -> None:
        # It read "submodules hold work, so Remove from disk is not offered: . (the walk ...)".
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            removable, detail, found = checks_git.submodule_removal(
                path,
                recheck_scenes.GIT,
                checks_git.LOCAL_WORK_NONE,
                True,
                None,
                checks_git.WalkBudget(launches=0),
            )
        self.assertEqual((removable, found), (False, False))
        self.assertTrue(detail.startswith("the submodule walk did not finish"), detail)
        self.assertNotIn(": .", detail)
        self.assertNotIn("hold work", detail)

    def test_a_reftable_or_a_linked_refs_folder_that_does_not_open_is_unread(self) -> None:
        # A reftable table git cannot open, and a linked folder `os.walk` did not follow, were
        # each passed over by `rev-list` with exit 0. Refusals are simulated, not made on disk.
        with tempfile.TemporaryDirectory() as git_dir:
            table = os.path.join(git_dir, "reftable", "0x01-0x01-abcd.ref")
            os.makedirs(os.path.dirname(table))
            open(table, "w").close()
            os.makedirs(os.path.join(git_dir, "elsewhere"))
            os.makedirs(os.path.join(git_dir, "refs", "heads"))
            os.symlink(
                os.path.join(git_dir, "elsewhere"), os.path.join(git_dir, "refs", "heads", "team")
            )
            self.assertFalse(checks_git.refs_unreadable(git_dir))
            opener, lister = os.open, os.scandir

            def refuse_open(name: Any, *rest: Any, **named: Any) -> int:
                if os.fspath(name) == table:
                    raise PermissionError(13, "Permission denied", table)
                return opener(name, *rest, **named)

            def refuse_listing(name: Any = ".") -> Any:
                if os.path.realpath(os.fspath(name)).endswith("elsewhere"):
                    raise PermissionError(13, "Permission denied", name)
                return lister(name)

            with unittest.mock.patch.object(checks_git.os, "open", refuse_open):
                self.assertTrue(checks_git.refs_unreadable(git_dir))
            with unittest.mock.patch.object(checks_git.os, "scandir", refuse_listing):
                self.assertTrue(checks_git.refs_unreadable(git_dir))

    def test_a_named_pipe_under_refs_is_unread_and_does_not_stall_the_scan(self) -> None:
        # A blocking open of a named pipe waits for a writer that never comes, past any budget.
        for where in (("refs", "heads", "pipe"), ("packed-refs",)):
            with self.subTest(where=where), tempfile.TemporaryDirectory() as git_dir:
                os.makedirs(os.path.join(git_dir, "refs", "heads"))
                pipe = os.path.join(git_dir, *where)
                os.mkfifo(pipe)
                answers: List[bool] = []
                scan = threading.Thread(
                    target=lambda found=answers, folder=git_dir: found.append(
                        checks_git.refs_unreadable(folder)
                    ),
                    daemon=True,
                )
                scan.start()
                scan.join(5)
                if scan.is_alive():
                    # Release the blocked open so the thread ends, then fail.
                    os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
                    scan.join(5)
                    self.fail("the scan blocked opening a named pipe")
                self.assertEqual(answers, [True])

    def test_a_named_pipe_as_fetch_head_is_unread_and_does_not_stall_the_walk(self) -> None:
        # A blocking open of a FETCH_HEAD or ORIG_HEAD pipe held the walk past its deadline.
        for name in checks_git.PSEUDO_REFS:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as git_dir:
                pipe = os.path.join(git_dir, name)
                os.mkfifo(pipe)
                answers: List[Any] = []
                scan = threading.Thread(
                    target=lambda found=answers, folder=git_dir: found.append(
                        checks_git.pseudo_ref_commits(folder)
                    ),
                    daemon=True,
                )
                scan.start()
                scan.join(5)
                if scan.is_alive():
                    # Release the blocked open so the thread ends, then fail.
                    os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
                    scan.join(5)
                    self.fail("the read blocked opening a named pipe")
                self.assertEqual(answers, [None])

    def test_a_fetch_head_past_the_read_limit_is_unread(self) -> None:
        # Read to 1 MiB, a larger FETCH_HEAD dropped every name past it without a word.
        with tempfile.TemporaryDirectory() as git_dir:
            line = "{}\t\tbranch 'b' of https://h.invalid/r\n"
            with open(os.path.join(git_dir, "FETCH_HEAD"), "w") as handle:
                handle.write(line.format("a" * 40) * (1024 * 1024 // 40))
                handle.write(line.format("b" * 40))
            self.assertIsNone(checks_git.pseudo_ref_commits(git_dir))
            with open(os.path.join(git_dir, "FETCH_HEAD"), "w") as handle:
                handle.write(line.format("b" * 40))
            self.assertEqual(checks_git.pseudo_ref_commits(git_dir), ["b" * 40])

    def test_the_refs_scan_reads_the_clock_inside_a_large_folder(self) -> None:
        # Read only per folder, 12,000 loose refs in one folder ran 43 ms on a 15 ms budget.
        class Clock(checks_git.WalkBudget):
            asked = 0

            def expired(self) -> bool:
                self.asked += 1
                return self.asked > 1

        with tempfile.TemporaryDirectory() as git_dir:
            # In `refs` itself, the first folder scanned, so only the count reads the clock again.
            heads = os.path.join(git_dir, "refs")
            os.makedirs(heads)
            for number in range(checks_git.REFS_SCAN_CLOCK_FILES + 1):
                open(os.path.join(heads, "b{}".format(number)), "w").close()
            clock = Clock()
            self.assertTrue(checks_git.refs_unreadable(git_dir, clock))
            self.assertEqual(clock.asked, 2)

    def test_the_retired_folder_walk_reads_the_clock_inside_a_large_folder(self) -> None:
        # Read only per folder, 150,000 tracked files in one folder ran 0.53 s on a 10 ms budget.
        class Clock(checks_git.WalkBudget):
            asked = 0

            def expired(self) -> bool:
                self.asked += 1
                return self.asked > 1

        with tempfile.TemporaryDirectory() as folder:
            data = os.path.join(folder, "data")
            os.makedirs(data)
            names = ["f{}".format(number) for number in range(checks_git.REFS_SCAN_CLOCK_FILES + 1)]
            for name in names:
                open(os.path.join(data, name), "w").close()
            listing = "".join(
                "100644 {} 0\tvendor/data/{}\0".format("0" * 40, name) for name in names
            )
            tracked = checks_git.tracked_by_index(listing)
            assert tracked is not None
            clock = Clock()
            self.assertEqual(
                checks_git.untracked_left(folder, "data", "vendor", tracked, clock),
                "its work tree could not be read",
            )
            self.assertEqual(clock.asked, 2)

    def test_the_tracked_path_lookup_reads_the_clock_while_it_is_built(self) -> None:
        # A parent index of 150,000 entries is read into sets before the first answer.
        class Clock(checks_git.WalkBudget):
            def expired(self) -> bool:
                return True

        listing = "".join(
            "100644 {} 0\tvendor/f{}\0".format("0" * 40, number)
            for number in range(checks_git.REFS_SCAN_CLOCK_FILES + 1)
        )
        tracked = checks_git.tracked_by_index(listing, Clock())
        assert tracked is not None
        self.assertEqual(tracked("vendor/f1"), checks_git.INDEX_UNREAD)
        with tempfile.TemporaryDirectory() as folder:
            open(os.path.join(folder, "f1"), "w").close()
            self.assertEqual(
                checks_git.untracked_left(folder, "f1", "vendor", tracked, Clock()),
                "its work tree could not be read",
            )

    def test_a_spent_budget_stops_the_refs_scan_as_unread(self) -> None:
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            budget = checks_git.WalkBudget(seconds=0)
            self.assertTrue(checks_git.refs_unreadable(os.path.join(path, ".git"), budget))
            self.assertFalse(checks_git.refs_unreadable(os.path.join(path, ".git")))

    def test_an_ignored_file_beside_the_parents_own_in_a_retired_folder_withholds(self) -> None:
        # The parent tracks `vendor/data/readme.txt`; `vendor/data/notes.local`, ignored, was
        # the retired submodule's, and a folder holding one tracked file passed for the parent's.
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            scene.git(path, "rm", "--quiet", "-f", "vendor")
            scene.git(path, "rm", "--quiet", "-f", ".gitmodules")
            os.makedirs(os.path.join(path, "vendor", "data"))
            with open(os.path.join(path, "vendor", "data", "readme.txt"), "w") as handle:
                handle.write("the parent's\n")
            with open(os.path.join(path, ".gitignore"), "w") as handle:
                handle.write("*.local\n")
            scene.git(path, "add", ".gitignore", "vendor/data/readme.txt")
            scene.git(path, "commit", "--quiet", "-m", "vendor is ours now")
            scene.git(path, "push", "--quiet", "origin", "main")
            self.assertEqual(self.inspect(path)["removal_command"], "rm -rf " + path)
            with open(os.path.join(path, "vendor", "data", "notes.local"), "w") as handle:
                handle.write("only here\n")
            self.assertEqual(self.inspect(path)["removal_command"], "")

    def test_the_checkouts_own_status_does_not_enter_its_submodules(self) -> None:
        # With `--ignore-submodules=none` every inspection read every submodule's work tree,
        # walked or not; the walk reads them when a removal depends on it.
        argvs: List[List[str]] = []
        real = checks_git.git

        def recording(repo_path: str, arguments: List[str], *rest: Any, **keywords: Any) -> Any:
            argvs.append(list(arguments))
            return real(repo_path, arguments, *rest, **keywords)

        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            with unittest.mock.patch.object(checks_git, "git", recording):
                checks_git.tree_status(path, recheck_scenes.GIT)
        (status,) = [argv for argv in argvs if "status" in argv]
        self.assertIn("--ignore-submodules=dirty", status)

    def test_a_commit_only_fetch_head_or_orig_head_reaches_withholds(self) -> None:
        with self.scene.isolated() as scene:
            path = self.checkout(scene)
            scene.git(path, "rm", "--quiet", "-f", "vendor")
            scene.git(path, "rm", "--quiet", "-f", ".gitmodules")
            scene.git(path, "commit", "--quiet", "-m", "retired")
            scene.git(path, "push", "--quiet", "origin", "main")
            git_dir = os.path.join(path, ".git", "modules", "vendor")
            here = ("--git-dir=" + git_dir, "--work-tree=" + git_dir)
            tree = scene.git(git_dir, *here, "write-tree").strip()
            commit = scene.git(git_dir, *here, "commit-tree", "-m", "dangling", tree).strip()
            for name in ("FETCH_HEAD", "ORIG_HEAD"):
                with self.subTest(name=name):
                    with open(os.path.join(git_dir, name), "w") as handle:
                        handle.write(commit + "\n")
                    record = self.inspect(path)
                    self.assertEqual(record["removal_command"], "")
                    os.remove(os.path.join(git_dir, name))


class TheCloneDestinationIsFree(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-destination-")
        self.addCleanup(shutil.rmtree, self.directory, True)

    def command(self, name: str) -> str:
        return resolvers_git.reference_clone_command(
            {
                "remote_url": "https://example.invalid/x.git",
                "path": os.path.join(self.directory, name),
                "remote_rewrite_local": False,
            }
        )

    def test_a_full_clone_named_shallow_uses_its_stem(self) -> None:
        os.makedirs(os.path.join(self.directory, "x.shallow"))
        command = self.command("x.shallow")
        self.assertNotIn(".shallow.shallow", command)
        self.assertTrue(command.endswith(os.path.join(self.directory, "x.shallow-2")), command)

    def test_an_existing_destination_takes_the_next_suffix(self) -> None:
        os.makedirs(os.path.join(self.directory, "y"))
        self.assertTrue(self.command("y").endswith(os.path.join(self.directory, "y.shallow")))
        os.makedirs(os.path.join(self.directory, "y.shallow"))
        self.assertTrue(self.command("y").endswith(os.path.join(self.directory, "y.shallow-2")))
        os.makedirs(os.path.join(self.directory, "y.shallow-2"))
        self.assertTrue(self.command("y").endswith(os.path.join(self.directory, "y.shallow-3")))


if __name__ == "__main__":
    unittest.main()
