"""Build and tool caches: per-cache thresholds, orphans at any size, the 100 MB line floor, the
suggested AutoPkg cap, the chained *Remove from disk*, and asking a tool where its cache is.

Fixtures only. Every tool is a file in a temp directory that nothing executes: the ask goes to a
scripted runner, and a runner that raises proves nothing was asked. Sizes are megabytes, so the
floor is scaled to 1 MB where a test is not about the floor's own value.
"""

import hashlib
import os
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple

import build_caches
import cache_locations
import dtconfig
import operator_cache
import repo_caches
from resolution_model import Resolution, shell_argument, shell_command

MB = 10**6
WEEK = cache_locations.ASK_MAX_AGE_SECONDS


def config(**thresholds: float) -> Dict[str, Any]:
    """A config whose `caches` block has the defaults, with `thresholds` (in GB) laid over."""
    caches = dict(dtconfig.FALLBACK_DEFAULTS["caches"])
    caches.update({"{}_threshold_gb".format(tool): value for tool, value in thresholds.items()})
    return {"caches": caches}


def location(tool: str, root: str, binary: str = "") -> cache_locations.Location:
    return {
        "tool": tool,
        "binary": binary,
        "identity": [],
        "asked_epoch": 0,
        "location": root,
        "error": "",
        "asked_now": False,
    }


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-build-caches-")
        self.addCleanup(shutil.rmtree, self.root)
        floor = unittest.mock.patch.object(operator_cache, "LISTED_FLOOR_BYTES", MB)
        floor.start()
        self.addCleanup(floor.stop)

    def file(self, relative: str, size: int, mtime: float = 0) -> str:
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(b"x" * size)
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def bazel_base(self, workspace: str, size: int, suffix: str = "") -> str:
        name = hashlib.md5(workspace.encode()).hexdigest() + suffix
        base = os.path.join(self.root, "bazel", name)
        self.file(os.path.join("bazel", name, "README"), 0)
        with open(os.path.join(base, "README"), "w") as handle:
            handle.write(
                "WORKSPACE: {}\n\nThe first line of this file is easy to parse.\n".format(workspace)
            )
        self.file(os.path.join("bazel", name, "execroot", "blob"), size)
        return base

    def bazel_rows(self, threshold: int) -> List[Resolution]:
        surveyed = build_caches.survey_one(
            "bazel", location("bazel", os.path.join(self.root, "bazel")), threshold
        )
        return build_caches.resolve_tool(surveyed, threshold)


class PerCacheThresholds(Case):
    def whole(self, tool: str, size: int, threshold: int) -> List[Resolution]:
        self.file(os.path.join(tool, "blob"), size)
        binary = os.path.join(self.root, "bin", "pip3" if tool == "pip" else tool)
        surveyed = build_caches.survey_one(
            tool, location(tool, os.path.join(self.root, tool), binary), threshold
        )
        return build_caches.resolve_tool(surveyed, threshold)

    def test_each_tool_reads_its_own_key(self) -> None:
        settings = config(go=0.001, pip=50, npm=0, bazel=3, precommit=4)
        self.assertEqual(build_caches.threshold_bytes(settings, "go"), MB)
        self.assertEqual(build_caches.threshold_bytes(settings, "pip"), 50 * 10**9)
        self.assertEqual(build_caches.threshold_bytes(settings, "npm"), 0)
        self.assertEqual(build_caches.threshold_bytes(settings, "bazel"), 3 * 10**9)
        self.assertEqual(build_caches.threshold_bytes(settings, "precommit"), 4 * 10**9)

    def test_over_its_threshold_one_line_with_the_tools_own_command(self) -> None:
        rows = self.whole("go", 3 * MB, 2 * MB)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["category"], "go-cache")
        self.assertFalse(rows[0]["blocks_light"])
        self.assertEqual(shlex.split(rows[0]["items"][0]["command"]), ["go", "clean", "-cache"])
        self.assertIn("GoCacheThresholdGB", rows[0]["command_note"])

    def test_pip_is_cleaned_by_the_binary_that_was_asked(self) -> None:
        rows = self.whole("pip", 3 * MB, 2 * MB)
        self.assertEqual(shlex.split(rows[0]["items"][0]["command"]), ["pip3", "cache", "purge"])

    def test_under_its_threshold_nothing(self) -> None:
        self.assertEqual(self.whole("npm", 1 * MB, 2 * MB), [])

    def test_zero_turns_the_size_lines_off_and_walks_nothing(self) -> None:
        self.file("go/blob", 3 * MB)
        surveyed = build_caches.survey_one("go", location("go", os.path.join(self.root, "go")), 0)
        self.assertFalse(surveyed["walked"])
        self.assertEqual(build_caches.resolve_tool(surveyed, 0), [])

    def test_the_report_reads_the_threshold_now_not_at_the_survey(self) -> None:
        # A changed setting starts no run: the survey stays, and the rows follow the setting.
        self.file("go/blob", 3 * MB)
        surveyed = build_caches.survey_one(
            "go", location("go", os.path.join(self.root, "go"), "/x/go"), 2 * MB
        )
        support = os.path.join(self.root, "support")
        os.makedirs(support)
        build_caches.publish(support, [surveyed])
        status = os.path.join(support, "status.json")
        self.assertEqual(len(build_caches.resolve(status, config(go=0.002))), 1)
        self.assertEqual(build_caches.resolve(status, config(go=0.004)), [])


class OrphansAtAnySize(Case):
    def test_a_base_whose_checkout_is_gone_is_listed_at_any_size_and_any_threshold(self) -> None:
        # The real floor, not the scaled one: an orphan frees what nothing can read again.
        with unittest.mock.patch.object(operator_cache, "LISTED_FLOOR_BYTES", 100 * MB):
            gone = os.path.join(self.root, "gone-checkout")
            base = self.bazel_base(gone, 10)
            for threshold in (0, 10**12):
                rows = self.bazel_rows(threshold)
                self.assertEqual(len(rows), 1, threshold)
                entry = rows[0]["items"][0]
                self.assertEqual(entry["path"], base)
                self.assertEqual(
                    shlex.split(entry["command"]),
                    ["chmod", "-R", "u+w", base, "&&", "rm", "-rf", base],
                )

    def test_a_gone_pre_commit_config_is_listed_at_any_size(self) -> None:
        store = os.path.join(self.root, "pre-commit")
        os.makedirs(store)
        connection = sqlite3.connect(os.path.join(store, "db.db"))
        connection.execute("create table configs (path text)")
        connection.execute(
            "insert into configs values (?)", (os.path.join(self.root, "gone.yaml"),)
        )
        connection.commit()
        connection.close()
        surveyed = build_caches.survey_one("precommit", location("precommit", store), 0)
        rows = build_caches.resolve_tool(surveyed, 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["category"], "pre-commit")
        self.assertEqual(rows[0]["items"][0]["command"], "pre-commit gc")
        self.assertIn("gone.yaml", rows[0]["detail"])

    def test_a_deleting_sibling_an_unmounted_volume_and_a_live_server_get_no_line(self) -> None:
        self.bazel_base(os.path.join(self.root, "gone"), 10, suffix="_tmp_66150_abc")
        self.bazel_base("/Volumes/not-mounted-dt-test/repo", 10)
        alive = self.bazel_base(os.path.join(self.root, "gone-but-running"), 10)
        self.file(os.path.join(alive, "server", "server.pid.txt"), 0)
        with open(os.path.join(alive, "server", "server.pid.txt"), "w") as handle:
            handle.write(str(os.getpid()))
        self.assertEqual(self.bazel_rows(10**12), [])


class TheFloorsValue(unittest.TestCase):
    def test_the_floor_is_100_mb(self) -> None:
        self.assertEqual(operator_cache.LISTED_FLOOR_BYTES, 100 * 10**6)


class TheFloor(Case):
    def test_a_live_base_under_the_floor_is_not_listed_while_one_over_it_is(self) -> None:
        small_checkout = os.path.join(self.root, "small")
        big_checkout = os.path.join(self.root, "big")
        os.makedirs(small_checkout)
        os.makedirs(big_checkout)
        self.bazel_base(small_checkout, MB // 2)
        big = self.bazel_base(big_checkout, 2 * MB)
        rows = self.bazel_rows(1)
        self.assertEqual([entry["path"] for entry in rows[0]["items"]], [big])
        self.assertEqual(
            shlex.split(rows[0]["items"][0]["command"]),
            ["cd", big_checkout, "&&", "bazel", "clean", "--expunge_async"],
        )

    def test_a_whole_cache_under_the_floor_is_not_listed_even_over_its_threshold(self) -> None:
        self.file("npm/blob", MB // 2)
        surveyed = build_caches.survey_one(
            "npm", location("npm", os.path.join(self.root, "npm"), "/x/npm"), 1
        )
        self.assertEqual(build_caches.resolve_tool(surveyed, 1), [])

    def test_an_autopkg_recipe_under_the_floor_gets_no_line(self) -> None:
        cache = os.path.join(self.root, "Cache")
        self.file("Cache/local.install.Big/Big-1.pkg", 2 * MB)
        self.file("Cache/local.install.Small/Small-1.pkg", MB // 2)
        rows = operator_cache.resolve(operator_cache.survey(cache, 1, set()))
        names = [entry["name"] for entry in rows[0]["items"]]
        self.assertTrue(any(name.startswith("Big Cache") for name in names), names)
        self.assertFalse(any(name.startswith("Small Cache") for name in names), names)


class SuggestedCap(Case):
    def test_two_newest_at_the_top_and_two_newest_downloads_per_recipe(self) -> None:
        cache = os.path.join(self.root, "Cache")
        # ChatGPT: four built packages, the newest two 4 and 3 MB; one 5 MB download and its
        # sidecar, which is not a version.
        for index, size in enumerate((9, 2, 3, 4), start=1):
            self.file("Cache/local.install.ChatGPT/C-{}.pkg".format(index), size * MB, 1000 + index)
        self.file("Cache/local.install.ChatGPT/downloads/C.dmg", 5 * MB, 2000)
        self.file("Cache/local.install.ChatGPT/downloads/C.dmg.info.json", 7 * MB, 3000)
        # Go: three downloads named by version, the newest two 2 and 1 MB; receipts do not count.
        for index, size in enumerate((8, 1, 2), start=1):
            self.file(
                "Cache/local.install.Go/downloads/go-{}.pkg".format(index), size * MB, 1000 + index
            )
        self.file("Cache/local.install.Go/receipts/r.plist", 6 * MB, 5000)
        found = operator_cache.survey(cache, 1, set())
        self.assertEqual(found["rollback_bytes"], (4 + 3 + 5) * MB + (2 + 1) * MB)
        self.assertEqual(found["rollback_unread"], [])

    def test_the_figure_rounds_up_to_a_tenth_of_a_gigabyte(self) -> None:
        found: Any = {"rollback_bytes": 4_510_000_000, "rollback_unread": []}
        sentence = operator_cache.suggested_cap_sentence(found)
        self.assertIn(
            " 4.6 GB would hold every recipe's current and one previous download", sentence
        )
        self.assertIn("AutopkgOperatorCacheThresholdGB -float 4.6`", sentence)
        found["rollback_bytes"] = 4_600_000_000
        self.assertIn(" 4.6 GB would", operator_cache.suggested_cap_sentence(found))

    def test_an_unread_folder_makes_the_figure_a_floor(self) -> None:
        found: Any = {
            "rollback_bytes": 10**8,
            "rollback_unread": ["local.install.X (PermissionError)"],
        }
        sentence = operator_cache.suggested_cap_sentence(found)
        self.assertIn("At least that: 1 folder did not read (local.install.X", sentence)

    def test_the_finding_over_its_threshold_states_it(self) -> None:
        cache = os.path.join(self.root, "Cache")
        self.file("Cache/local.install.A/A-1.pkg", 3 * MB)
        row = operator_cache.resolve(operator_cache.survey(cache, 1, set()))[0]
        self.assertIn(
            "0.1 GB would hold every recipe's current and one previous download", row["detail"]
        )


class ChainedRemoval(Case):
    def setUp(self) -> None:
        super().setUp()
        parent = os.path.join(self.root, "var-tmp")
        for attribute, value in (
            ("BAZEL_DEFAULT_PARENT", parent),
            ("BAZEL_RC_FILES", ()),
            ("ENVIRONMENT", {"USER": "tester"}),
        ):
            patcher = unittest.mock.patch.object(cache_locations, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.bazel_root = os.path.join(parent, "_bazel_tester")
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status = os.path.join(self.support, "status.json")

    def checkout(self, name: str, precommit: bool) -> str:
        path = os.path.join(self.root, name)
        os.makedirs(path)
        if precommit:
            self.file(os.path.join(name, ".pre-commit-config.yaml"), 0)
        return path

    def with_base(self, checkout: str) -> str:
        base = os.path.join(self.bazel_root, hashlib.md5(checkout.encode()).hexdigest())
        os.makedirs(base)
        with open(os.path.join(base, "README"), "w") as handle:
            handle.write("WORKSPACE: {}\n".format(checkout))
        # Bazel writes both; only the bare file survives a newline in the path.
        with open(os.path.join(base, "DO_NOT_BUILD_HERE"), "w") as handle:
            handle.write(checkout)
        return base

    def chain(self, checkout: str) -> Tuple[str, str]:
        records = [
            {"path": checkout, "removal_command": shell_command("rm -rf", shell_argument(checkout))}
        ]
        repo_caches.chain_removals(records, self.status)
        return str(records[0]["removal_command"]), str(records[0].get("removal_note", ""))

    def test_bazel_first_then_the_checkout_then_gc_each_only_after_the_last(self) -> None:
        checkout = self.checkout("both", precommit=True)
        base = self.with_base(checkout)
        command, note = self.chain(checkout)
        self.assertEqual(
            shlex.split(command),
            [
                "(cd",
                checkout,
                "&&",
                "bazel",
                "clean",
                "--expunge_async)",
                "&&",
                "rm",
                "-rf",
                checkout,
                "&&",
                "pre-commit",
                "gc",
            ],
        )
        self.assertIn("Runs 3 parts in order", note)
        self.assertIn(base, note)
        self.assertIn("size not measured", note)

    def test_the_bazel_part_only_with_an_output_base_naming_this_checkout(self) -> None:
        checkout = self.checkout("precommit-only", precommit=True)
        self.with_base(os.path.join(self.root, "another-checkout"))
        command, note = self.chain(checkout)
        self.assertEqual(shlex.split(command), ["rm", "-rf", checkout, "&&", "pre-commit", "gc"])
        self.assertNotIn("bazel", command)
        self.assertIn("Runs 2 parts", note)

    def test_gc_only_with_a_pre_commit_config(self) -> None:
        checkout = self.checkout("bazel-only", precommit=False)
        self.with_base(checkout)
        command, _ = self.chain(checkout)
        self.assertTrue(command.endswith("rm -rf " + checkout), command)

    def test_neither_leaves_the_removal_as_it_was_with_no_note(self) -> None:
        checkout = self.checkout("plain", precommit=False)
        command, note = self.chain(checkout)
        self.assertEqual((command, note), ("rm -rf " + checkout, ""))

    def test_the_note_has_the_bases_size_from_the_last_survey(self) -> None:
        checkout = self.checkout("sized", precommit=False)
        base = self.with_base(checkout)
        surveyed = build_caches.survey_one("bazel", location("bazel", self.bazel_root), 0)
        surveyed["entries"][0]["bytes"] = 1_400_000_000
        build_caches.publish(self.support, [surveyed])
        _, note = self.chain(checkout)
        self.assertIn("{} (1.4 GB as of the last third-party run)".format(base), note)

    def test_hostile_values_reach_each_program_as_one_inert_argument(self) -> None:
        # Through a real shell, with every program a script on PATH that prints its arguments
        # and its directory, so nothing is cleaned and the parse is the shell's own.
        fakes = os.path.join(self.root, "fakes")
        os.makedirs(fakes)
        for program in ("bazel", "rm", "pre-commit"):
            script = os.path.join(fakes, program)
            with open(script, "w") as handle:
                handle.write('#!/bin/sh\nprintf "%s\\0" "{}" "$(pwd -P)" "$@"\n'.format(program))
            os.chmod(script, 0o755)
        for index, value in enumerate(
            (
                "Some App",
                "$(touch pwned)",
                "`touch pwned`",
                "O'Brien",
                'quote"inside',
                "semi;colon",
                "new\nline",
            )
        ):
            with self.subTest(value=value):
                checkout = os.path.join(self.root, "hostile{}".format(index), value)
                os.makedirs(checkout)
                with open(os.path.join(checkout, ".pre-commit-config.yaml"), "w"):
                    pass
                self.with_base(checkout)
                command, _ = self.chain(checkout)
                scratch = os.path.join(self.root, "cwd{}".format(index))
                os.makedirs(scratch)
                echoed = subprocess.run(
                    ["/bin/sh", "-c", command],
                    capture_output=True,
                    text=True,
                    cwd=scratch,
                    env={"PATH": fakes},
                    check=False,
                )
                real, here = os.path.realpath(checkout), os.path.realpath(scratch)
                self.assertEqual(
                    echoed.stdout.split("\0")[:-1],
                    [
                        "bazel",
                        real,
                        "clean",
                        "--expunge_async",
                        "rm",
                        here,
                        "-rf",
                        checkout,
                        "pre-commit",
                        here,
                        "gc",
                    ],
                    command,
                )
                self.assertEqual(os.listdir(scratch), [], "a substitution ran: " + command)


class AskingWhereACacheIs(Case):
    def setUp(self) -> None:
        super().setUp()
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.asked: List[List[str]] = []
        self.answers: Dict[str, Tuple[int, str, str]] = {}

    def tool(self, name: str) -> str:
        path = os.path.join(self.bin, name)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\nexit 99\n")
        os.chmod(path, 0o755)
        return path

    def runner(self, argv: List[str], timeout: int) -> Tuple[int, str, str]:
        del timeout
        self.asked.append(list(argv))
        return self.answers.get(os.path.basename(argv[0]), (0, "/caches/" + argv[0] + "\n", ""))

    def refusing(self, argv: List[str], timeout: int) -> Tuple[int, str, str]:
        raise AssertionError("asked between asks: {}".format(argv))

    def locate(self, now: float, runner: Any = None) -> Dict[str, cache_locations.Location]:
        return cache_locations.locations(self.support, [self.bin], runner or self.runner, now)

    def test_asked_once_then_not_again_while_the_binary_and_the_week_hold(self) -> None:
        go = self.tool("go")
        first = self.locate(1_000_000)
        self.assertEqual(self.asked, [[go, "env", "GOCACHE"]])
        self.assertEqual(first["go"]["location"], "/caches/" + go)
        # Between asks nothing is executed: a runner that raises proves it.
        again = self.locate(1_000_000 + WEEK - 1, self.refusing)
        self.assertEqual(again["go"]["location"], "/caches/" + go)

    def test_a_week_passing_asks_again(self) -> None:
        self.tool("go")
        self.locate(1_000_000)
        self.locate(1_000_000 + WEEK)
        self.assertEqual(len(self.asked), 2)

    def test_a_changed_binary_asks_again(self) -> None:
        go = self.tool("go")
        self.locate(1_000_000)
        status = os.stat(go)
        os.utime(go, ns=(status.st_atime_ns, status.st_mtime_ns + 10**9))
        self.locate(1_000_001)
        self.assertEqual(len(self.asked), 2, "mtime")
        os.remove(go)
        replacement = self.tool("go")
        self.locate(1_000_002)
        self.assertEqual(len(self.asked), 3, "inode")
        self.assertEqual(self.asked[-1][0], replacement)

    def test_a_failed_ask_leaves_the_location_unknown_never_a_default(self) -> None:
        self.tool("npm")
        self.answers["npm"] = (1, "", "npm ERR! something")
        found = self.locate(1_000_000)
        self.assertEqual(found["npm"]["location"], "")
        self.assertIn("exited 1", found["npm"]["error"])
        surveyed = build_caches.survey_one("npm", found["npm"], 1)
        self.assertFalse(surveyed["walked"])
        rows = build_caches.resolve_tool(surveyed, 1)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["actionable"])
        self.assertEqual(rows[0]["items"], [])
        self.assertIn("not established", rows[0]["detail"])

    def test_an_answer_that_is_not_a_path_is_unknown_too(self) -> None:
        self.tool("pip3")
        self.answers["pip3"] = (0, "cache disabled\n", "")
        self.assertEqual(self.locate(1_000_000)["pip"]["location"], "")

    def test_a_tool_not_on_the_path_is_never_asked_and_gets_no_row(self) -> None:
        found = self.locate(1_000_000, self.refusing)
        self.assertEqual(found["go"]["binary"], "")
        surveyed = build_caches.survey_one("go", found["go"], 1)
        self.assertEqual(build_caches.resolve_tool(surveyed, 1), [])

    def test_apples_shim_directory_is_never_asked(self) -> None:
        self.assertEqual(cache_locations.first_on_path(("pip3",), ["/usr/bin"]), "")

    def test_a_link_elsewhere_to_apples_shim_is_never_asked(self) -> None:
        # Resolved, not read by the directory it is listed in: /usr/bin/pip3 opens the Command
        # Line Tools installer on a Mac without them, whatever directory links to it.
        os.symlink("/usr/bin/pip3", os.path.join(self.bin, "pip3"))
        self.assertEqual(cache_locations.first_on_path(("pip3",), [self.bin]), "")

    def test_a_recheck_asks_nothing(self) -> None:
        self.tool("go")
        found = cache_locations.locations(
            self.support, [self.bin], self.refusing, 1_000_000, ask=False
        )
        self.assertEqual(found["go"]["location"], "")
        self.assertIn("not asked yet", found["go"]["error"])


class RcAndEnvironment(unittest.TestCase):
    def test_the_last_startup_output_user_root_wins_and_configs_are_not_read(self) -> None:
        lines = [
            "# a comment",
            "startup --output_user_root=/first",
            "build --jobs 4",
            "startup:ci --output_user_root=/ci-only",
            "startup --host_jvm_args=-Xmx2g --output_user_root /second",
        ]
        self.assertEqual(cache_locations.output_user_root(lines), "/second")

    def test_pre_commit_home_then_xdg_then_the_default(self) -> None:
        cases: Tuple[Tuple[Dict[str, str], str], ...] = (
            ({"PRE_COMMIT_HOME": "/p"}, "/p"),
            ({"XDG_CACHE_HOME": "/x"}, "/x/pre-commit"),
            ({}, "/h/.cache/pre-commit"),
        )
        for environment, expected in cases:
            with unittest.mock.patch.object(cache_locations, "ENVIRONMENT", environment):
                with unittest.mock.patch.object(cache_locations, "HOME", "/h"):
                    self.assertEqual(
                        cache_locations.precommit_location()["location"], expected, environment
                    )


if __name__ == "__main__":
    unittest.main()
