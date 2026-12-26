"""Tests for the bare-binary inventory, against fixture files and runners scripted per question.

The two real-binary cases - Go build info read off an installed `gh` and `glab` - are in
`test_binary_version`, and skip where those binaries are absent."""

import datetime
import json
import os
import plistlib
import shutil
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Sequence, Tuple

import binary_version
import cli_tools
import dtcommon
import munki_managed
import progress
import resolutions
import typed_fixtures


class Normalization(unittest.TestCase):
    def test_collapses_the_same_way_the_app_matcher_does(self):
        import checks_autopkg

        for name in ("GitHubCLI", "Suspicious Package", "1Password 7"):
            self.assertEqual(cli_tools.normalize(name), checks_autopkg.normalize(name))


class PathResolution(unittest.TestCase):
    def test_earlier_directory_shadows_a_later_one(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            for root in (first, second):
                target = os.path.join(root, "tool")
                open(target, "w").close()
                os.chmod(target, 0o755)
            self.assertEqual(
                cli_tools.resolve_on_path("tool", [first, second]),
                os.path.join(first, "tool"),
            )

    def test_absent_tool_resolves_to_empty_not_none(self):
        self.assertEqual(cli_tools.resolve_on_path("definitely-not-a-tool", ["/usr/bin"]), "")

    def test_a_non_executable_file_is_not_a_match(self):
        with tempfile.TemporaryDirectory() as root:
            target = os.path.join(root, "tool")
            open(target, "w").close()
            os.chmod(target, 0o644)
            self.assertEqual(cli_tools.resolve_on_path("tool", [root]), "")


class RecipeAnnotation(unittest.TestCase):
    def blank(self, name):
        return {
            "name": name,
            "path": "/x",
            "version": "1",
            "version_source": "",
            "module": "",
            "recipe": "",
            "recipe_types": [],
        }

    def test_matches_on_the_binary_name(self):
        entry = self.blank("glab")
        cli_tools.annotate_recipe(entry, {"glab": {"download": [], "pkg": []}})
        self.assertEqual(entry["recipe"], "glab")
        self.assertEqual(entry["recipe_types"], ["download", "pkg"])

    def test_matches_through_an_alias_when_the_names_differ(self):
        # The case nothing about the binary reveals: gh is published as GitHubCLI.
        entry = self.blank("gh")
        cli_tools.annotate_recipe(entry, {"githubcli": {"install": []}})
        self.assertEqual(entry["recipe"], "GitHubCLI")

    def test_an_install_recipe_counts_only_from_a_repo_that_is_added(self):
        # make-override needs the recipe to resolve, and one in a repo nobody added does not:
        # a reachable `.download` beside it says nothing about the `.install`.
        added = typed_fixtures.recipe_option(
            "com.github.someone.download.glab", "glab", "download", "someone-recipes", True
        )
        install = typed_fixtures.recipe_option(
            "com.github.other.install.glab", "glab", "install", "other-recipes", False
        )
        entry = self.blank("glab")
        cli_tools.annotate_recipe(entry, {"glab": {"download": [added], "install": [install]}})
        self.assertEqual(entry["installable_types"], [])
        self.assertIn("other-recipes", entry["recipe_note"])
        install["repo_configured"] = True
        entry = self.blank("glab")
        cli_tools.annotate_recipe(entry, {"glab": {"download": [added], "install": [install]}})
        self.assertEqual(entry["installable_types"], ["install"])

    def test_no_match_leaves_the_fields_empty_rather_than_guessing(self):
        entry = self.blank("munkipkg")
        cli_tools.annotate_recipe(entry, {"somethingelse": {"download": []}})
        self.assertEqual(entry["recipe"], "")
        self.assertEqual(entry["recipe_types"], [])


class Describe(unittest.TestCase):
    def test_says_so_when_nothing_is_found(self):
        self.assertIn("none of the tracked names", cli_tools.describe([])[0])

    def test_counts_the_versions_read_without_execution(self):
        tools = [
            typed_fixtures.cli_tool(
                name="glab",
                path="/x",
                version="1.92.1",
                version_source=cli_tools.SOURCE_BUILDINFO,
                module="m",
                recipe="glab",
                recipe_types=["download"],
            ),
            typed_fixtures.cli_tool(
                name="jq",
                path="/y",
                version="1.7.1",
                version_source=cli_tools.SOURCE_FLAG,
                module="",
                recipe="",
                recipe_types=[],
            ),
        ]
        header = cli_tools.describe(tools)[0]
        self.assertIn("2 tracked and found", header)
        self.assertIn("1 read without executing", header)

    def test_an_unknown_version_is_stated_not_blank(self):
        tools = [
            typed_fixtures.cli_tool(
                name="x",
                path="/x",
                version="",
                version_source="",
                module="",
                recipe="",
                recipe_types=[],
            )
        ]
        rendered = "\n".join(cli_tools.describe(tools))
        self.assertIn("version unknown", rendered)


if __name__ == "__main__":
    unittest.main()


class DefaultsAgree(unittest.TestCase):
    """Three copies of the same default exist, and only one of them is ever consulted."""

    def test_dtconfig_matches_the_module_constants(self):
        import dtconfig

        autopkg = dtconfig.FALLBACK_DEFAULTS["autopkg"]
        # `autopkg_config.get("cli_tools", TRACKED_DEFAULT)` never reaches its fallback, because
        # dtconfig always supplies the key. Editing only the module constant is therefore a
        # silent no-op - which is exactly what happened when claude was first added.
        self.assertEqual(list(autopkg["cli_tools"]), list(cli_tools.TRACKED_DEFAULT))
        # `cli_search_path` deliberately does *not* match the module constant any more. Empty in
        # dtconfig means "ask the shell", and the constant is only the fallback for when the
        # shell cannot be asked. They matched before, and that is precisely how a guessed order
        # came to be treated as the operator's real PATH: ~/bin first, where the shell has it
        # eighteenth, so every claim about which of two copies runs was inverted.
        self.assertEqual(
            list(autopkg["cli_search_path"]), [], "empty means ask the shell, not this list"
        )
        self.assertTrue(cli_tools.SEARCH_PATH_DEFAULT, "the fallback still needs to exist")

    def test_the_example_config_matches_too(self):
        import json
        import os

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "config", "config.example.json")) as handle:
            example = json.load(handle)["autopkg"]
        self.assertEqual(list(example["cli_tools"]), list(cli_tools.TRACKED_DEFAULT))
        self.assertEqual(
            list(example["cli_search_path"]), [], "the example defers to the shell too"
        )

    def test_every_self_update_command_names_a_tracked_tool(self):
        # A verb for a tool nobody tracks is dead configuration, and would never be reported.
        for name in cli_tools.SELF_UPDATE_COMMANDS:
            self.assertIn(name, cli_tools.TRACKED_DEFAULT, name)

    def test_a_self_updating_tool_keeps_both_channels(self):
        tools = [
            typed_fixtures.cli_tool(
                name="claude",
                path="/x",
                version="1.0",
                version_source="version-flag",
                module="",
                recipe="claude",
                recipe_types=["download"],
                self_update="claude update",
                upstream_version="",
                currency="",
            )
        ]
        rendered = " ".join(cli_tools.describe(tools))
        # The recipe is where an upstream version comes from; the verb is what a human runs.
        # Reporting only one of them would hide half the answer.
        self.assertIn("recipe claude", rendered)
        self.assertIn("claude update", rendered)


class SigningRead(unittest.TestCase):
    """A signature says whether a binary came from a publisher, and nothing more than that."""

    def read(self, stdout: str, stderr: str = "") -> str:
        def runner(argv: List[str], timeout: int = 0) -> Tuple[int, str, str]:
            return 0, stdout, stderr

        return cli_tools.read_signing("/x", runner)

    def test_a_team_id_is_returned(self):
        self.assertEqual(
            self.read("", "Signature=adhoc\nTeamIdentifier=VEKTX9H2N7\n"), "VEKTX9H2N7"
        )

    def test_a_team_id_wins_over_the_adhoc_line(self):
        # codesign prints both for some binaries; the Team ID is the more specific answer.
        self.assertEqual(self.read("TeamIdentifier=W6RC2CZR58\nSignature=adhoc\n"), "W6RC2CZR58")

    def test_not_set_is_not_a_team_id(self):
        self.assertEqual(
            self.read("Signature=adhoc\nTeamIdentifier=not set\n"), cli_tools.SIGNING_ADHOC
        )

    def test_no_signature_at_all_is_unsigned(self):
        self.assertEqual(
            self.read("", "code object is not signed at all\n"), cli_tools.SIGNING_UNSIGNED
        )

    def test_adhoc_does_not_mean_locally_built(self):
        # The trap worth a test: `jq` and `rg` on this machine are adhoc *release downloads*,
        # while `ffmpeg` is a local build. Nothing in the signature separates them, so the value
        # is reported and never used to infer intent.
        self.assertEqual(self.read("Signature=adhoc\n"), cli_tools.SIGNING_ADHOC)
        self.assertNotIn("built", cli_tools.SIGNING_ADHOC)

    def test_an_unverifiable_publisher_is_called_out_in_the_report(self):
        rendered = " ".join(
            cli_tools.describe(
                [
                    typed_fixtures.cli_tool(
                        name="ffmpeg",
                        path="/x",
                        version="9.0.1",
                        version_source="version-flag",
                        module="",
                        recipe="ffmpeg",
                        recipe_types=["download"],
                        self_update="",
                        recipe_available=True,
                        recipe_note="",
                        upstream_version="",
                        currency="",
                        signing=cli_tools.SIGNING_ADHOC,
                    )
                ]
            )
        )
        self.assertIn("not verifiably the publisher's build", rendered)

    def test_a_team_signed_tool_says_nothing_extra(self):
        rendered = " ".join(
            cli_tools.describe(
                [
                    typed_fixtures.cli_tool(
                        name="gh",
                        path="/x",
                        version="2.9",
                        version_source="go-buildinfo",
                        module="",
                        recipe="GitHubCLI",
                        recipe_types=["download"],
                        self_update="",
                        recipe_available=True,
                        recipe_note="",
                        upstream_version="",
                        currency="",
                        signing="VEKTX9H2N7",
                    )
                ]
            )
        )
        self.assertNotIn("not verifiably", rendered, "the expected case is not worth a note")


class OSBundledBinaries(unittest.TestCase):
    """macOS ships some of these tools itself, and Apple patches its own copies.

    `jq` has been at /usr/bin/jq since Sequoia. Comparing a shadowing ~/bin copy against a
    public release and calling the gap closable misreads it twice: the release is not what the OS
    tracks, and installing over it changes nothing a shell resolves while the shadow stays first
    on the path.
    """

    def signing_runner(self, platform_binaries):
        """A codesign stand-in. Real `-dv` output prints the platform line for Apple's own."""

        def runner(argv, timeout):
            del timeout
            target = argv[-1]
            if target in platform_binaries:
                return 0, "Identifier=com.apple.jq\nPlatform identifier=26\n", ""
            return 0, "Identifier=jq\nSignature=adhoc\n", ""

        return runner

    def test_a_platform_binary_is_recognized_as_apples(self) -> None:
        runner = self.signing_runner({"/usr/bin/jq"})
        self.assertEqual(cli_tools.read_signing("/usr/bin/jq", runner), cli_tools.SIGNING_APPLE_OS)

    def test_a_third_party_binary_is_not_promoted_by_living_in_usr_bin(self) -> None:
        # Anyone can drop a file in /usr/bin; the platform marker is what settles it.
        runner = self.signing_runner(set())
        self.assertEqual(cli_tools.read_signing("/usr/bin/jq", runner), cli_tools.SIGNING_ADHOC)

    def test_the_shadowed_os_copy_is_reported_for_a_tool_in_home_bin(self) -> None:
        runner = self.signing_runner({"/usr/bin/jq"})
        with unittest.mock.patch.object(cli_tools.os.path, "isfile", lambda p: p == "/usr/bin/jq"):
            found = cli_tools.os_bundled_copy("jq", "/Users/x/bin/jq", runner)
        self.assertEqual(found, "/usr/bin/jq")

    def test_a_tool_resolved_from_the_os_copy_reports_no_shadow(self) -> None:
        # The tracked binary *is* the OS one, so there is nothing shadowing anything.
        runner = self.signing_runner({"/usr/bin/jq"})
        with unittest.mock.patch.object(cli_tools.os.path, "isfile", lambda p: p == "/usr/bin/jq"):
            self.assertEqual(cli_tools.os_bundled_copy("jq", "/usr/bin/jq", runner), "")

    def test_a_tool_the_os_does_not_ship_reports_nothing(self) -> None:
        runner = self.signing_runner({"/usr/bin/jq"})
        with unittest.mock.patch.object(cli_tools.os.path, "isfile", lambda p: False):
            self.assertEqual(cli_tools.os_bundled_copy("gh", "/Users/x/bin/gh", runner), "")


class TheSearchOrderComesFromTheShell(unittest.TestCase):
    """The order that decides which of two copies runs is asked for, never assumed.

    A hardcoded list had `~/bin` first. The real order on this machine has it eighteenth, behind
    `/usr/bin` — because `/etc/zprofile` runs `path_helper`, which puts the system directories
    first, and `~/.zshrc` then *appends* `~/bin` rather than prepending it. So `jq` resolves to
    Apple's copy, the audited copy was one the shell never ran, and every claim about shadowing
    was inverted.
    """

    def runner_returning(self, stdout: str, code: int = 0):
        def runner(argv, timeout):
            del argv, timeout
            return code, stdout, ""

        return runner

    def test_the_shell_path_is_parsed_in_order(self) -> None:
        runner = self.runner_returning("/usr/local/bin:/usr/bin:/Users/x/bin\n")
        order, error = cli_tools.shell_search_path(runner)
        self.assertEqual(error, "")
        self.assertEqual(order, ["/usr/local/bin", "/usr/bin", "/Users/x/bin"])

    def test_a_duplicated_directory_keeps_only_its_first_position(self) -> None:
        # This PATH really does list ~/bin twice, and the shell resolves at the first hit.
        runner = self.runner_returning("/Users/x/bin:/usr/bin:/Users/x/bin\n")
        order, _ = cli_tools.shell_search_path(runner)
        self.assertEqual(order, ["/Users/x/bin", "/usr/bin"])

    def test_only_the_last_line_is_read(self) -> None:
        # A dotfile that prints something on startup would otherwise poison the answer.
        runner = self.runner_returning("welcome to your shell\n/usr/bin:/bin\n")
        order, _ = cli_tools.shell_search_path(runner)
        self.assertEqual(order, ["/usr/bin", "/bin"])

    def test_a_failing_shell_reports_why_rather_than_an_empty_path(self) -> None:
        order, error = cli_tools.shell_search_path(self.runner_returning("", code=1))
        self.assertEqual(order, [])
        self.assertIn("unreadable", error)

    def test_a_trailing_slash_is_the_same_directory(self) -> None:
        # Every consumer compares against os.path.dirname, which never ends in a slash.
        runner = self.runner_returning("/opt/homebrew/bin/:/usr/bin:/opt/homebrew/bin\n")
        order, _ = cli_tools.shell_search_path(runner)
        self.assertEqual(order, ["/opt/homebrew/bin", "/usr/bin"])


class ADotDotEntryResolvesThroughItsSymlink(unittest.TestCase):
    """`<root>/link/../c` is `c` beside the link's target, not `<root>/c`, as the kernel walks it.

    Two executables named `tool`, one at each reading; the shell's own lookup decides which is
    right, and the inventory's must land on the same file.
    """

    def test_resolution_matches_the_shell(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = os.path.realpath(temporary)
            lexical = os.path.join(root, "c", "tool")
            physical = os.path.join(root, "elsewhere", "c", "tool")
            for path, label in ((lexical, "lexical"), (physical, "physical")):
                os.makedirs(os.path.dirname(path))
                with open(path, "w") as handle:
                    handle.write("#!/bin/sh\necho {}\n".format(label))
                os.chmod(path, 0o755)
            os.makedirs(os.path.join(root, "elsewhere", "inner"))
            os.symlink(os.path.join(root, "elsewhere", "inner"), os.path.join(root, "link"))
            entry = os.path.join(root, "link", "..", "c")

            def runner(argv: Sequence[str], timeout: int) -> Tuple[int, str, str]:
                del argv, timeout
                return 0, entry + "/:/usr/bin\n", ""

            order, _ = cli_tools.shell_search_path(runner)
            self.assertEqual(order, [entry, "/usr/bin"], "`..` is kept, the trailing slash is not")
            resolved = cli_tools.resolve_on_path("tool", order)
            shell = subprocess.run(
                ["/bin/sh", "-c", "command -v tool"],
                env={"PATH": entry},
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertTrue(os.path.samefile(shell, physical), shell)
            self.assertTrue(os.path.samefile(resolved, physical), resolved)


class AnAliasKeepsTheRecipeItsNameMatched(unittest.TestCase):
    """`examplectl` matches a recipe; the file it links to is `examplectl-1.3.2`, which does not."""

    def test_the_survivor_takes_the_match_a_symlink_sibling_found(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            real = os.path.join(root, "examplectl-1.3.2")
            with open(real, "w") as handle:
                handle.write("")
            link = os.path.join(root, "examplectl")
            os.symlink(real, link)
            survivor = typed_fixtures.cli_tool(name="examplectl-1.3.2", path=real)
            matched = typed_fixtures.cli_tool(
                name="examplectl",
                path=link,
                recipe="ExampleCtl",
                install_recipe="ExampleCtl.install",
                recipe_types=["download", "install"],
                installable_types=["install"],
                recipe_available=True,
            )
            kept = cli_tools.collapse_aliases([survivor, matched])
        self.assertEqual([tool["name"] for tool in kept], ["examplectl-1.3.2"])
        self.assertEqual(kept[0]["aliases"], ["examplectl"])
        self.assertEqual(
            (kept[0]["recipe"], kept[0]["install_recipe"], kept[0]["recipe_available"]),
            ("ExampleCtl", "ExampleCtl.install", True),
        )


class DiscoveryIsAFloorNotACeiling(unittest.TestCase):
    """The configured list names tools somebody thought of; the path contains the ones in use.

    `coderabbit` had an `.install` recipe in the org and was invisible for one reason only: it
    was not in an eight-name tuple. Sweeping the resolved search path found 85 executables where
    the tuple named 8, and 9 of those have `.install` recipes available today.
    """

    def test_apples_own_directories_are_excluded(self) -> None:
        # /usr/bin alone is roughly a thousand names nothing here can act on, and the sealed
        # system volume is out of scope by the same rule that excludes apple_bundled apps.
        for directory in cli_tools.SYSTEM_BINARY_DIRS:
            self.assertEqual(cli_tools.executables_on([directory]), [])

    def test_cryptex_and_apple_internal_paths_are_excluded_by_marker(self) -> None:
        # By marker rather than exact path: the cryptex paths contain a generated component.
        for directory in (
            "/System/Cryptexes/App/usr/bin",
            "/var/run/com.apple.security.cryptexd/x/usr/bin",
            "/Library/Apple/usr/bin",
        ):
            self.assertEqual(cli_tools.executables_on([directory]), [])

    def test_an_absent_directory_is_skipped_rather_than_raising(self) -> None:
        self.assertEqual(cli_tools.executables_on(["/no/such/place"]), [])

    def test_only_executable_files_are_named(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            for name, mode in (("runnable", 0o755), ("data", 0o644)):
                target = os.path.join(directory, name)
                with open(target, "w") as handle:
                    handle.write("x")
                os.chmod(target, mode)
            os.mkdir(os.path.join(directory, "subdir"))
            self.assertEqual(cli_tools.executables_on([directory]), ["runnable"])


class ADiscoveredToolIsNeverExecuted(unittest.TestCase):
    """Naming a tool is what opts into running it.

    `/usr/local/munki` is on this machine's path and contains `preflight`, `postflight` and
    `removepackages`, which do real work when invoked. Sweeping the path and running
    `--version` on everything would have executed all three. `binary_version.read_version`
    warns about exactly this in its own docstring: enumerating callers want build info alone.
    """

    def no_receipt(
        self, argv: Sequence[str], *arguments: Any, **keywords: Any
    ) -> Tuple[int, str, str]:
        """The receipt lookup is the one question the safe reader may ask, and it finds nothing.

        Anything else - the target itself above all - fails the test. Left to the real `run`,
        the lookup asked this Mac's receipt database about a temp file.
        """
        del arguments, keywords
        if list(argv[:2]) != [binary_version.PKGUTIL, "--file-info"]:
            raise AssertionError("buildinfo_only ran: " + " ".join(argv))
        return 1, "", "No receipt for '{}' found at '/'.".format(argv[2])

    def test_buildinfo_only_reports_nothing_rather_than_running_the_binary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "dangerous")
            with open(target, "w") as handle:
                handle.write("#!/bin/sh\necho SHOULD NOT RUN\n")
            os.chmod(target, 0o755)
            with unittest.mock.patch.object(cli_tools.dtcommon, "run", self.no_receipt):
                version, source, module = cli_tools.buildinfo_only(target)
        self.assertEqual(version, "")
        self.assertEqual(source, cli_tools.SOURCE_NONE)
        self.assertEqual(module, "")

    def test_buildinfo_only_never_reports_the_flag_source(self) -> None:
        # The flag source is the one that requires execution, so it must be unreachable here.
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "tool")
            with open(target, "wb") as handle:
                handle.write(b"\xcf\xfa\xed\xfe" + b"\x00" * 64)
            with unittest.mock.patch.object(cli_tools.dtcommon, "run", self.no_receipt):
                _, source, _ = cli_tools.buildinfo_only(target)
        self.assertNotEqual(source, cli_tools.SOURCE_FLAG)


class ADiscoveredBinaryIsNeverExecuted(unittest.TestCase):
    """The execution boundary is per tool, and it has to cover the tool's other copies too.

    An operator naming a tool is what opts into running it; a copy of that name further down
    the search path does not change who chose it. Reading a version flag off every copy
    regardless reached `/usr/bin/ruby`, `/usr/bin/gem`, `/usr/bin/bundle` and
    `/usr/local/MacGPG2/bin/gpg` on this machine - five of the six tools with a second copy
    were discovered rather than named - which is precisely the sweep discovery avoids by using
    `buildinfo_only` for the winner.
    """

    def test_the_reader_has_no_default_so_a_caller_must_choose(self):
        import inspect

        parameter = inspect.signature(cli_tools.other_copies_on_path).parameters["reader"]
        self.assertIs(
            parameter.default,
            inspect.Parameter.empty,
            "a default here is how every copy came to be executed",
        )

    def test_the_given_reader_is_the_only_thing_that_touches_a_copy(self):
        asked = []

        def recording_reader(path):
            asked.append(path)
            return "1.0", "recorded", ""

        with tempfile.TemporaryDirectory() as directory:
            first = os.path.join(directory, "one")
            second = os.path.join(directory, "two")
            for where in (first, second):
                os.makedirs(where)
                target = os.path.join(where, "tool")
                with open(target, "w") as handle:
                    handle.write("#!/bin/sh\nexit 9\n")
                os.chmod(target, 0o755)
            copies = cli_tools.other_copies_on_path(
                "tool", os.path.join(first, "tool"), [first, second], recording_reader
            )
        self.assertEqual(asked, [os.path.join(second, "tool")])
        self.assertEqual(copies, [{"path": os.path.join(second, "tool"), "version": "1.0"}])


class ACollisionIsNamedRatherThanMatched(unittest.TestCase):
    """A wrong match promises a fix that installs different software.

    Each entry is evidence somebody checked: the org's `Dialog` is a French telephony app,
    `github` is a shim into a GUI app, and `ggrep` is a symlink to Apple's BSD grep.
    """

    def test_a_collision_blocks_matching_entirely(self) -> None:
        entry = typed_fixtures.cli_tool(name="dialog", recipe="", recipe_types=[], recipe_note="")
        cli_tools.annotate_recipe(entry, {"dialog": {"install": ["repo"]}})
        self.assertEqual(entry["recipe"], "", "a named collision must never match")
        self.assertIn("swiftDialog", entry["recipe_note"])

    def test_every_collision_explains_itself(self) -> None:
        for name, note in cli_tools.RECIPE_COLLISIONS.items():
            self.assertGreater(len(note), 40, "{} states no reason".format(name))

    def test_an_alias_and_a_collision_never_name_the_same_tool(self) -> None:
        # One says "match this instead", the other says "match nothing". Both is incoherent.
        overlap = set(cli_tools.RECIPE_ALIASES) & set(cli_tools.RECIPE_COLLISIONS)
        self.assertEqual(overlap, set())


class MunkiManagedToolsAreNotOurProblem(unittest.TestCase):
    """The same exemption app bundles get, applied to executables.

    Without it `santactl` reported behind upstream while `santa` sat in munki's
    `ManagedInstalls` — the same class of error as reporting Falcon as needing a recipe.
    Matching has to happen at the product level: munki enforces `santa`, the executable is
    `santactl`, and nothing derives one from the other except a map.
    """

    def index(self, names: List[str]) -> munki_managed.ManagedIndex:
        return typed_fixtures.managed_index(
            item_count=len(names),
            # Lowercased, the form munki's item names are matched in.
            mapped_names={name.lower() for name in names},
            catalog_source="test",
        )

    def test_the_product_name_matches_where_the_executable_does_not(self) -> None:
        self.assertEqual(cli_tools.RECIPE_ALIASES["santactl"], "santa")

    def test_munki_item_names_are_mapped_where_they_differ_from_the_recipe(self) -> None:
        # Published as MacadminsPython, enforced as python_recommended_signed.
        self.assertEqual(
            cli_tools.MUNKI_ITEM_ALIASES["managed_python3"], "python_recommended_signed"
        )

    def test_an_unavailable_index_exempts_nothing(self) -> None:
        # Fail open on the exemption: if munki cannot be read, claiming it manages something
        # would hide a real finding.
        blank = self.index(["santa"])
        blank["available"] = False
        self.assertFalse(munki_managed.is_managed(blank, "santa", "/x"))


class ResolvingTheUnknowns(unittest.TestCase):
    """Two more version sources, in increasing cost, for tools nothing has answered for.

    Measured before either was built, because the obvious lever was the weak one: of 34 unknown
    versions here the receipt sweep answers 3 and the version flag answers 23 — while only 12
    tools in the whole inventory have an upstream figure to compare a version against.
    """

    def setUp(self) -> None:
        # The receipt cache is keyed on the receipts directory, and the real one moves whenever
        # anything installs a package - an MDM can do that mid-test. This one moves when a test
        # adds a receipt.
        self.receipts = tempfile.mkdtemp(prefix="downtimer-receipts-")
        self.addCleanup(shutil.rmtree, self.receipts)
        patcher = unittest.mock.patch.object(binary_version, "RECEIPTS_DIRECTORY", self.receipts)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tool(self, **overrides: Any) -> cli_tools.CliTool:
        fields: Dict[str, Any] = dict(
            name="aws",
            path="/usr/local/bin/aws",
            version="",
            version_source="",
            module="",
            signing="94KV3E626L",
        )
        fields.update(overrides)
        return typed_fixtures.cli_tool(**fields)

    def config(self, execute: bool = False) -> dict:
        self.support = tempfile.mkdtemp(prefix="downtimer-unknowns-")
        return {
            "status_path": os.path.join(self.support, "status.json"),
            "autopkg": {"cli_execute_version_flag": execute},
        }

    def test_a_receipt_answers_without_executing_anything(self):
        with (
            unittest.mock.patch.object(
                cli_tools,
                "receipt_versions",
                lambda paths, support: {paths[0]: ("2.33.20", "com.amazon.aws.cli2")},
            ),
            unittest.mock.patch.object(cli_tools, "read_version") as runner,
        ):
            tools = [self.tool()]
            cli_tools.resolve_unknown_versions(tools, self.config())
        self.assertEqual(tools[0]["version"], "2.33.20")
        self.assertEqual(tools[0]["version_source"], "pkg-bom")
        runner.assert_not_called()

    def test_the_version_flag_is_off_unless_asked_for(self):
        with (
            unittest.mock.patch.object(
                cli_tools, "receipt_versions", lambda paths, support: {paths[0]: ("", "")}
            ),
            unittest.mock.patch.object(cli_tools, "read_version") as runner,
        ):
            tools = [self.tool()]
            cli_tools.resolve_unknown_versions(tools, self.config(execute=False))
        runner.assert_not_called()
        self.assertEqual(tools[0]["version"], "", "unknown rather than guessed")

    def test_enabled_it_runs_only_what_somebody_signed(self):
        # The argument for executing a binary is that somebody can be held to the build. An
        # adhoc signature is exactly the case where nobody can.
        with (
            unittest.mock.patch.object(
                cli_tools,
                "receipt_versions",
                lambda paths, support: {path: ("", "") for path in paths},
            ),
            unittest.mock.patch.object(
                cli_tools, "read_version", return_value=("9.9.9", "version-flag", "")
            ) as runner,
        ):
            tools = [
                self.tool(),
                self.tool(name="bazel", path="/b/bazel", signing="adhoc"),
                self.tool(name="ffmpeg", path="/f/ffmpeg", signing=""),
            ]
            cli_tools.resolve_unknown_versions(tools, self.config(execute=True))
        self.assertEqual([call.args[0] for call in runner.call_args_list], ["/usr/local/bin/aws"])
        self.assertEqual(tools[0]["version"], "9.9.9")
        self.assertEqual([tools[1]["version"], tools[2]["version"]], ["", ""])

    def placeholder_with_receipt(self, rewritten: bool) -> cli_tools.CliTool:
        """`packer` as measured: build info says `(devel)`, its package's receipt says 1.15.0.

        The receipt, its bill of materials and the binary are fixtures; `pkgutil --files` is
        answered for that one package and raises on anything else.
        """
        payload = tempfile.mkdtemp(prefix="downtimer-packer-")
        self.addCleanup(shutil.rmtree, payload)
        binary = os.path.join(payload, "usr", "local", "bin", "packer")
        os.makedirs(os.path.dirname(binary))
        with open(binary, "w") as binary_handle:
            binary_handle.write("go binary")
        installed = 1_770_877_409
        written = installed + (binary_version.RECEIPT_WRITE_GRACE_SECONDS + 60 if rewritten else -1)
        os.utime(binary, (written, written))
        with open(os.path.join(self.receipts, "com.hashicorp.Packer.plist"), "wb") as receipt:
            plistlib.dump(
                {
                    "PackageIdentifier": "com.hashicorp.Packer",
                    "PackageVersion": "1.15.0",
                    "InstallPrefixPath": payload.lstrip("/"),
                    "InstallDate": datetime.datetime.fromtimestamp(
                        installed, datetime.timezone.utc
                    ).replace(tzinfo=None),
                },
                receipt,
            )

        def pkgutil(argv: List[str], timeout: int = 0) -> Tuple[int, str, str]:
            if argv != ["/usr/sbin/pkgutil", "--files", "com.hashicorp.Packer"]:
                raise AssertionError("asked {}".format(argv))
            return 0, "usr\nusr/local\nusr/local/bin\nusr/local/bin/packer\n", ""

        tools = [
            self.tool(
                name="packer",
                path=binary,
                version=binary_version.GO_DEVEL_PLACEHOLDER,
                version_source=binary_version.SOURCE_BUILDINFO,
                module="github.com/hashicorp/packer",
                signing="D38WU7D763",
            )
        ]
        with (
            unittest.mock.patch.object(dtcommon, "run", pkgutil),
            unittest.mock.patch.object(cli_tools, "read_version") as runner,
        ):
            cli_tools.resolve_unknown_versions(tools, self.config(execute=True))
        runner.assert_not_called()
        return tools[0]

    def test_a_placeholder_is_dated_by_a_receipt_its_file_has_not_moved_past(self):
        tool = self.placeholder_with_receipt(rewritten=False)
        self.assertEqual(tool["version"], "1.15.0")
        self.assertEqual(tool["version_source"], binary_version.SOURCE_RECEIPT_BOM)
        self.assertEqual(tool["receipt_package"], "com.hashicorp.Packer")

    def test_a_placeholder_keeps_itself_when_the_file_was_rewritten_since(self):
        tool = self.placeholder_with_receipt(rewritten=True)
        self.assertEqual(tool["version"], binary_version.GO_DEVEL_PLACEHOLDER)
        self.assertEqual(tool["version_source"], binary_version.SOURCE_BUILDINFO)

    def test_a_receipt_that_is_no_release_does_not_replace_a_placeholder(self):
        with unittest.mock.patch.object(
            cli_tools,
            "receipt_versions",
            lambda paths, support: {paths[0]: ("(devel)", "com.example.tool")},
        ):
            tools = [self.tool(version="(devel)", version_source="go-buildinfo")]
            cli_tools.resolve_unknown_versions(tools, self.config())
        self.assertEqual(tools[0]["version_source"], "go-buildinfo")

    def test_a_tool_that_already_has_a_version_is_left_alone(self):
        with unittest.mock.patch.object(cli_tools, "receipt_versions") as sweep:
            cli_tools.resolve_unknown_versions([self.tool(version="1.0")], self.config())
        sweep.assert_not_called()

    def test_the_receipt_sweep_is_cached_until_a_package_changes(self):
        config = self.config()
        support = os.path.dirname(config["status_path"])
        with unittest.mock.patch.object(
            binary_version, "receipts_from_boms", return_value={"/p": ("1.2.3", "com.example.pkg")}
        ) as sweep:
            first = cli_tools.receipt_versions(["/p"], support)
            second = cli_tools.receipt_versions(["/p"], support)
            self.assertEqual(sweep.call_count, 1, "the second run reads the cache")
            with open(os.path.join(self.receipts, "com.example.pkg.plist"), "wb") as handle:
                handle.write(b"")
            cli_tools.receipt_versions(["/p"], support)
        self.assertEqual((first["/p"][0], second["/p"][0]), ("1.2.3", "1.2.3"))
        self.assertEqual(sweep.call_count, 2, "a package landing sends the next run to the sweep")

    def test_an_unanswerable_path_is_cached_too(self):
        # Otherwise the 31 tools nothing can answer trigger a 3-second sweep on every run.
        config = self.config()
        support = os.path.dirname(config["status_path"])
        with unittest.mock.patch.object(
            binary_version, "receipts_from_boms", return_value={"/p": ("", "")}
        ) as sweep:
            cli_tools.receipt_versions(["/p"], support)
            cli_tools.receipt_versions(["/p"], support)
        self.assertEqual(sweep.call_count, 1)

    def binary(self, contents: str) -> str:
        """A real file to answer about, since the cache is keyed on its mtime."""
        support = tempfile.mkdtemp(prefix="downtimer-receipt-cache-")
        target = os.path.join(support, "coderabbit")
        with open(target, "w") as handle:
            handle.write(contents)
        return target

    def test_a_binary_that_replaced_itself_is_re_swept_rather_than_answered_from_cache(self):
        """The live failure: a self-updating tool reported behind for 70 days.

        The receipts never moved, so the token said the cache was good; the binary beside the
        receipt was two versions newer. This is the read the token cannot make.
        """
        config = self.config()
        support = os.path.dirname(config["status_path"])
        target = self.binary("0.6.5")
        with unittest.mock.patch.object(
            binary_version,
            "receipts_from_boms",
            return_value={target: ("0.6.5", "ai.coderabbit.cli")},
        ) as sweep:
            first = cli_tools.receipt_versions([target], support)
            with open(target, "w") as handle:  # the tool updates itself in place
                handle.write("0.7.8 is a different size")
            os.utime(target, ns=(0, os.stat(target).st_mtime_ns + 10**9))
            sweep.return_value = {
                target: ("", "")
            }  # the receipt is now older than the file it claims
            second = cli_tools.receipt_versions([target], support)
        self.assertEqual(first[target][0], "0.6.5")
        self.assertEqual(second[target][0], "", "the install-time version is not the one on disk")
        self.assertEqual(sweep.call_count, 2, "the changed file has to be asked about again")

    def test_a_file_that_has_not_moved_is_still_answered_from_cache(self):
        # The saving is the point: re-sweeping every run costs 3.1s for three answers.
        config = self.config()
        support = os.path.dirname(config["status_path"])
        target = self.binary("1.2.3")
        with unittest.mock.patch.object(
            binary_version,
            "receipts_from_boms",
            return_value={target: ("1.2.3", "com.example.pkg")},
        ) as sweep:
            cli_tools.receipt_versions([target], support)
            second = cli_tools.receipt_versions([target], support)
        self.assertEqual((second[target][0], sweep.call_count), ("1.2.3", 1))

    def test_an_empty_answer_survives_the_file_changing(self):
        # Nothing claimed the path, and rewriting a file does not create a receipt - so this
        # one cannot go stale, and re-sweeping it would pay 3.1s for the same empty answer.
        config = self.config()
        support = os.path.dirname(config["status_path"])
        target = self.binary("whatever")
        with unittest.mock.patch.object(
            binary_version, "receipts_from_boms", return_value={target: ("", "")}
        ) as sweep:
            cli_tools.receipt_versions([target], support)
            os.utime(target, ns=(0, os.stat(target).st_mtime_ns + 10**9))
            cli_tools.receipt_versions([target], support)
        self.assertEqual(sweep.call_count, 1)

    def test_a_cache_written_before_mtimes_were_recorded_is_re_swept_once(self):
        config = self.config()
        support = os.path.dirname(config["status_path"])
        target = self.binary("0.6.5")
        with open(os.path.join(support, cli_tools.RECEIPT_CACHE_FILENAME), "w") as handle:
            json.dump(
                {"receipts_token": cli_tools.receipts_token(), "versions": {target: "0.6.5"}},
                handle,
            )
        with unittest.mock.patch.object(
            binary_version,
            "receipts_from_boms",
            return_value={target: ("0.6.5", "ai.coderabbit.cli")},
        ) as sweep:
            cli_tools.receipt_versions([target], support)
        self.assertEqual(sweep.call_count, 1, "an answer with no recorded mtime is not trusted")


class EighteenFiguresDoNotExpireInOneInstant(unittest.TestCase):
    """Every upstream figure is fetched in one stage, so without care they share one clock.

    Measured on this machine: the same light took 8.6s with the cache warm and 112.4s after a
    gap longer than the window, because one gap retired the whole cohort and the next run paid
    for all eighteen. Two things kept rebuilding that cohort - a save that re-stamped entries
    nobody had asked about, and a single window every entry expired on.
    """

    def tool(self, name: str, version: str = "1.0", upstream: str = "2.0") -> cli_tools.CliTool:
        return typed_fixtures.cli_tool(name=name, version=version, upstream_version=upstream)

    def test_an_entry_served_from_cache_keeps_the_time_it_was_really_fetched(self):
        directory = tempfile.mkdtemp(prefix="downtimer-upstream-")
        served = {"gh": {"upstream_version": "2.0", "fetched_epoch": 1000}}
        cli_tools.save_upstream_cache(directory, [self.tool("gh")], served=served)
        with open(os.path.join(directory, cli_tools.UPSTREAM_CACHE_FILENAME)) as handle:
            written = json.load(handle)
        self.assertEqual(written["tools"]["gh"]["fetched_epoch"], 1000)

    def test_a_figure_that_changed_is_stamped_now(self):
        # Same name, different answer: that answer came from the network this run.
        directory = tempfile.mkdtemp(prefix="downtimer-upstream-")
        served = {"gh": {"upstream_version": "1.9", "fetched_epoch": 1000}}
        cli_tools.save_upstream_cache(directory, [self.tool("gh", upstream="2.0")], served=served)
        with open(os.path.join(directory, cli_tools.UPSTREAM_CACHE_FILENAME)) as handle:
            written = json.load(handle)
        self.assertGreater(written["tools"]["gh"]["fetched_epoch"], 1000)

    def test_a_run_that_asked_the_network_for_nothing_does_not_reset_the_clock(self):
        # The cohort-rebuilding half. A re-scan five minutes after a full fetch used to stamp
        # every entry with `now`, so eighteen clocks were reset by a run that made no request.
        directory = tempfile.mkdtemp(prefix="downtimer-upstream-")
        names = ["gh", "rg", "jq", "yq"]
        served = {
            name: {"upstream_version": "2.0", "fetched_epoch": 1000 + index}
            for index, name in enumerate(names)
        }
        cli_tools.save_upstream_cache(directory, [self.tool(name) for name in names], served=served)
        with open(os.path.join(directory, cli_tools.UPSTREAM_CACHE_FILENAME)) as handle:
            written = json.load(handle)
        stamps = [written["tools"][name]["fetched_epoch"] for name in names]
        self.assertEqual(stamps, [1000, 1001, 1002, 1003])

    def test_the_window_is_shortened_per_tool_and_never_lengthened(self):
        windows = {
            name: cli_tools.upstream_window_for(name)
            for name in ("gh", "rg", "jq", "yq", "aws", "coderabbit", "glab", "mint")
        }
        full = cli_tools.TIGHTEST_CONVERGENCE_WINDOW_SECONDS
        floor = full * (1 - cli_tools.UPSTREAM_SPLAY_FRACTION)
        for name, window in windows.items():
            with self.subTest(tool=name):
                self.assertLessEqual(window, full, "nothing is served staler than the window")
                self.assertGreaterEqual(window, floor)
        self.assertGreater(len(set(windows.values())), 1, "one window for all is the cohort")

    def test_the_window_is_the_same_on_every_run(self):
        # Wall-clock jitter would spread one cohort and build the next; a per-run random draw
        # would make a tool's freshness depend on a coin flip.
        self.assertEqual(
            cli_tools.upstream_window_for("coderabbit"), cli_tools.upstream_window_for("coderabbit")
        )

    def test_an_entry_past_its_own_window_is_not_served(self):
        directory = tempfile.mkdtemp(prefix="downtimer-upstream-")
        window = cli_tools.upstream_window_for("gh")
        with open(os.path.join(directory, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            json.dump(
                {
                    "schema": 1,
                    "tools": {
                        "gh": {
                            "upstream_version": "2.0",
                            "fetched_epoch": int(time.time()) - window - 5,
                        }
                    },
                },
                handle,
            )
        self.assertEqual(cli_tools.load_upstream_cache(directory), {})


class TheSlowStageReportsWhileItRuns(unittest.TestCase):
    def test_the_count_lands_beside_the_light_as_each_tool_answers(self):
        # One `autopkg run --check` per uncached tool is where light 3 spends its minutes, and
        # it said nothing at all until the last one returned.
        directory = tempfile.mkdtemp(prefix="downtimer-upstream-progress-")
        tools = [
            typed_fixtures.cli_tool(
                name=name,
                version="1.0",
                upstream_version="",
                currency="",
                recipe=name.title(),
                recipe_types=["download"],
                recipe_available=True,
                signing="ABCDE12345",
            )
            for name in ("gh", "rg", "jq")
        ]
        cli_tools.check_upstream(
            tools,
            "/usr/local/bin/autopkg",
            "",
            runner=lambda argv, timeout: (0, "Version: 2.0", ""),
            support_dir=directory,
        )
        row = progress.read(directory, "thirdparty")
        assert row is not None
        self.assertEqual((row["done"], row["total"]), (3, 3))
        self.assertEqual(row["stage"], cli_tools.UPSTREAM_STAGE)

    def test_a_fully_cached_stage_publishes_nothing(self):
        # Nothing was asked, so there is no work to report; the row would say 0 of 0.
        directory = tempfile.mkdtemp(prefix="downtimer-upstream-cached-")
        with open(os.path.join(directory, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            json.dump(
                {
                    "schema": 1,
                    "tools": {"gh": {"upstream_version": "2.0", "fetched_epoch": int(time.time())}},
                },
                handle,
            )
        tools = [
            typed_fixtures.cli_tool(
                name="gh",
                version="1.0",
                upstream_version="",
                currency="",
                recipe="GitHubCLI",
                recipe_types=["download"],
                recipe_available=True,
                signing="ABCDE12345",
            )
        ]
        cli_tools.check_upstream(
            tools,
            "/usr/local/bin/autopkg",
            "",
            runner=lambda argv, timeout: (0, "Version: 9.9", ""),
            support_dir=directory,
        )
        self.assertIsNone(progress.read(directory, "thirdparty"))
        self.assertEqual(tools[0]["upstream_version"], "2.0", "served from the cache")


class SigningComesFromTheFramework(unittest.TestCase):
    """One helper invocation over `SecStaticCode`, not 86 `codesign` processes and a text parse.

    Measured on this machine's whole inventory: 0.42s against 1.72s, and zero disagreements
    across all 86 binaries. The text reader stays as the fallback, so a dev tree that has only
    built `debug` still answers — by the slower route, with the same four values.
    """

    def row(self, **overrides) -> dict:
        entry = {
            "path": "/usr/local/bin/aws",
            "team_identifier": "",
            "adhoc": False,
            "platform_binary": False,
        }
        entry.update(overrides)
        return entry

    def test_a_platform_binary_outranks_the_missing_team_id(self):
        # Apple's own binaries have no Team ID at all, so checking the team first reports one
        # the OS ships as unsigned — indistinguishable from a blob in /usr/local.
        self.assertEqual(
            cli_tools.signing_from_provenance(self.row(platform_binary=True)),
            cli_tools.SIGNING_APPLE_OS,
        )

    def test_a_team_id_is_the_answer_when_there_is_one(self):
        self.assertEqual(
            cli_tools.signing_from_provenance(self.row(team_identifier="94KV3E626L")),
            "94KV3E626L",
        )

    def test_adhoc_is_distinguished_from_unsigned(self):
        self.assertEqual(
            cli_tools.signing_from_provenance(self.row(adhoc=True)), cli_tools.SIGNING_ADHOC
        )
        self.assertEqual(cli_tools.signing_from_provenance(self.row()), cli_tools.SIGNING_UNSIGNED)

    def test_a_missing_helper_falls_back_rather_than_guessing(self):
        with (
            unittest.mock.patch.object(cli_tools.app_provenance, "resolve_helper", return_value=""),
            unittest.mock.patch.object(
                cli_tools, "read_signing_identity", return_value=("ABCDE12345", "")
            ) as reader,
        ):
            answers = cli_tools.signing_for(["/bin/thing"], {})
        self.assertEqual(answers, ({"/bin/thing": "ABCDE12345"}, {}))
        reader.assert_called_once()

    def test_a_failing_helper_falls_back_too(self):
        with (
            unittest.mock.patch.object(
                cli_tools.app_provenance, "resolve_helper", return_value="/helper"
            ),
            unittest.mock.patch.object(
                cli_tools.app_provenance, "run_helper", return_value=([], "helper exploded")
            ),
            unittest.mock.patch.object(
                cli_tools, "read_signing_identity", return_value=("adhoc", "")
            ) as reader,
        ):
            answers = cli_tools.signing_for(["/bin/thing"], {})
        self.assertEqual(answers, ({"/bin/thing": "adhoc"}, {}))
        reader.assert_called_once()

    def test_a_path_the_helper_says_nothing_about_is_unsigned_not_missing(self):
        # Every asked path gets an answer, or the caller has to invent one and the inventory
        # ends up with an empty signing field that means two different things.
        with (
            unittest.mock.patch.object(
                cli_tools.app_provenance, "resolve_helper", return_value="/helper"
            ),
            unittest.mock.patch.object(
                cli_tools.app_provenance,
                "run_helper",
                return_value=([self.row(path="/bin/other", team_identifier="X")], ""),
            ),
        ):
            answers = cli_tools.signing_for(["/bin/thing"], {})
        self.assertEqual(answers, ({"/bin/thing": cli_tools.SIGNING_UNSIGNED}, {}))

    def test_nothing_is_asked_for_an_empty_inventory(self):
        with unittest.mock.patch.object(cli_tools.app_provenance, "resolve_helper") as resolve:
            self.assertEqual(cli_tools.signing_for([], {}), ({}, {}))
        resolve.assert_not_called()


# managed_python3 on a clean macOS 27.3.1 VM's first check on 2026-12-26: its Python.app bundle
# said 3.15.1, `io.macadmins.python.recommended`'s receipt 3.15.1.80795, and the recipe
# `Mac_Admins_Python.download` offered 3.15.1.80795, so the row read `3.15.1 -> 3.15.1.80795`.
CLEAN_VM_PYTHON = "/usr/local/bin/managed_python3"
CLEAN_VM_PYTHON_PACKAGE = "io.macadmins.python.recommended"


class AReceiptAddsTheBuildTheBundleLeftOff(unittest.TestCase):
    """A bundle-read version takes its receipt's figure only when that is the same release."""

    def tool(self, version: str = "3.15.1") -> cli_tools.CliTool:
        return typed_fixtures.cli_tool(
            name="managed_python3",
            path=CLEAN_VM_PYTHON,
            version=version,
            version_source=binary_version.SOURCE_BUNDLE,
            module="",
            signing="T4SK8ZXCXG",
        )

    def adopt(self, tool: cli_tools.CliTool, receipt: str, package: str = "") -> None:
        cli_tools.adopt_receipt_builds(
            [tool],
            lambda path: receipt,
            lambda path: package or CLEAN_VM_PYTHON_PACKAGE,
            {CLEAN_VM_PYTHON: "org.python.python"},
        )

    def test_the_clean_vms_python_is_current_against_its_recipe(self) -> None:
        tool = self.tool()
        self.adopt(tool, "3.15.1.80795")
        self.assertEqual(tool["version"], "3.15.1.80795")
        self.assertEqual(tool["version_source"], binary_version.SOURCE_RECEIPT)
        self.assertEqual(
            cli_tools.compare_currency(tool["version"], "3.15.1.80795"), cli_tools.CURRENCY_CURRENT
        )

    def test_an_older_build_of_the_same_release_is_still_behind(self) -> None:
        tool = self.tool()
        self.adopt(tool, "3.15.1.80001")
        self.assertEqual(
            cli_tools.compare_currency(tool["version"], "3.15.1.80795"), cli_tools.CURRENCY_BEHIND
        )

    def test_with_no_receipt_a_shorter_version_is_still_behind(self) -> None:
        # 1.2 against 1.2.1 is a real comparison; only a receipt may say which 1.2 this is.
        tool = self.tool("1.2")
        self.adopt(tool, "")
        self.assertEqual(tool["version"], "1.2")
        self.assertEqual(cli_tools.compare_currency("1.2", "1.2.1"), cli_tools.CURRENCY_BEHIND)

    def test_a_receipt_for_another_release_is_not_taken(self) -> None:
        tool = self.tool()
        self.adopt(tool, "3.14.2.70001")
        self.assertEqual(tool["version"], "3.15.1")
        self.assertEqual(tool["version_source"], binary_version.SOURCE_BUNDLE)

    def test_a_receipt_from_another_publishers_package_is_not_taken(self) -> None:
        tool = self.tool()
        self.adopt(tool, "3.15.1.7", package="com.example.bootstrap")
        self.assertEqual(tool["version"], "3.15.1")

    def recheck(self, receipt: Tuple[str, str], recorded: str) -> Dict[str, Any]:
        # /bin/sh stands in for the path, which a re-check requires to exist; every reader is faked.
        tool: Dict[str, Any] = {
            "name": "managed_python3",
            "path": "/bin/sh",
            "version": "3.15.1.80795",
            "version_source": binary_version.SOURCE_RECEIPT,
            "receipt_package": recorded,
            "upstream_version": "3.15.1.80795",
            "currency": cli_tools.CURRENCY_CURRENT,
        }
        with (
            unittest.mock.patch.object(
                resolutions.cli_tools,
                "buildinfo_only",
                return_value=("3.15.1", binary_version.SOURCE_BUNDLE, ""),
            ),
            unittest.mock.patch.object(
                resolutions.binary_version, "receipt_for", return_value=receipt
            ),
        ):
            (refreshed,) = resolutions.refresh_installed_versions(
                [tool], config={"autopkg": {"cli_tools": []}}
            )
        return refreshed

    def test_a_re_check_completes_the_bundle_version_from_the_same_package(self) -> None:
        refreshed = self.recheck(
            ("3.15.1.80795", CLEAN_VM_PYTHON_PACKAGE), recorded=CLEAN_VM_PYTHON_PACKAGE
        )
        self.assertEqual(refreshed["version"], "3.15.1.80795")
        self.assertEqual(refreshed["currency"], cli_tools.CURRENCY_CURRENT)

    def test_a_re_check_takes_no_receipt_the_light_did_not_accept(self) -> None:
        refreshed = self.recheck(("3.15.1.80795", "com.example.other"), recorded="")
        self.assertEqual(refreshed["version"], "3.15.1")
        self.assertEqual(refreshed["currency"], cli_tools.CURRENCY_BEHIND)
