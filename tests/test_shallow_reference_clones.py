"""A checkout that is already shallow, and the destination a shallow clone is offered.

The row's own advice made `fleet.shallow`, a depth-1 clone with no submodules whose packs are
fleet's tree at one commit, and the next light listed it again as larger than it needs to be,
with a command cloning it to `fleet.shallow.shallow`. Depth 1 is as small as a clone gets, and
the one smaller arrangement is the decision *Partial clone (`--filter=blob:none`) - rejected*.
"""

import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict

import checks_git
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
            (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config)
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
            (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config)
            (entry,) = row["items"]
            self.assertEqual(entry["command"], "", "removal offered over unpushed work")
            self.assertIn("local work", entry["name"])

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


class TheCloneDestinationIsFree(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-destination-")
        self.addCleanup(shutil.rmtree, self.directory, True)

    def command(self, name: str) -> str:
        return resolvers_git.reference_clone_command(
            {
                "remote_url": "https://example.invalid/x.git",
                "path": os.path.join(self.directory, name),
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
