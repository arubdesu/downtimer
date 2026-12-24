"""nvm's mirror decides node's upstream figure, and its token is in no file downtimer writes.

`NVM_NODEJS_ORG_MIRROR` is read from the `NvmNodejsOrgMirror` setting first, the login shell's
export second. With one, node is compared with the newest release on its line that the mirror's
`index.tab` - the file nvm reads - lists with this Mac's tarball, and `index.json` is never
asked; nodejs.org's figure stays beside it. The indexes here are the
shapes measured from an organization's mirror on 2026-12-07/08 - nodejs.org's formats, newest
first - and every fetch is a scripted runner, never the network.
"""

import contextlib
import io
import json
import os
import shlex
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Sequence, Tuple, cast

import checks_autopkg
import cli_tools
import dependencies
import dtcommon
import dtconfig
import munki_managed
import nvm_mirror
import recheck_scenes
import resolutions
import test_version_managers

SECRET = "placeholder-read-token"
MIRROR = "https://token:{}@mirror.corp.example.com/nodejs-dist-proxy/nodejs/".format(SECRET)
REDACTED = "https://***@mirror.corp.example.com/nodejs-dist-proxy/nodejs/"
# The two halves Settings stores apart: the URL in the preference, the credential in the keychain.
BARE = "https://mirror.corp.example.com/nodejs-dist-proxy/nodejs/"
CREDENTIAL = "token:" + SECRET
# The mirror as the handed-over command names it.
PLACEHOLDER_MIRROR = "https://{}@mirror.corp.example.com/nodejs-dist-proxy/nodejs/".format(
    nvm_mirror.CREDENTIAL_PLACEHOLDER
)
ARM = "arm64"
NO_RETRY: Dict[str, Any] = {"attempts_per_set": 1, "sets": 1}


def release(version: str, files: Sequence[str] = ("osx-arm64-tar", "osx-x64-tar")) -> Any:
    return {"version": "v" + version, "date": "2026-10-21", "files": list(files), "npm": "11.20.0"}


# Newest first, as measured. 27.0.0 has no arm64 tarball, so it is no figure on this Mac.
MEASURED_INDEX = [
    release("27.0.0", files=("linux-x64", "osx-x64-tar")),
    release("26.12.1"),
    release("26.12.0"),
    release("24.18.0"),
]


TAB_HEADER = "version\tdate\tfiles\tnpm\tv8\tuv\tzlib\topenssl\tmodules\tlts\tsecurity"


def tab_of(releases: Sequence[Any], lts: str = "-") -> str:
    """`releases` as nodejs.org's index.tab: its header, then one tab-separated row each."""
    rows = [TAB_HEADER]
    for entry in releases:
        rows.append(
            "\t".join(
                [entry["version"], entry["date"], ",".join(entry["files"]), entry["npm"]]
                + ["14.1.146.11", "1.51.0", "1.3.1", "3.5.4", "141", lts, "-"]
            )
        )
    return "\n".join(rows) + "\n"


# Measured 2026-12-07/08 on the same mirror: index.json's newest was 26.12.1 while index.tab, the
# file `nvm ls-remote` reads, listed 26.13.0, 26.13.1 and 26.14.0 above it, and `nvm install
# 26.14.0` downloaded that tarball from the mirror.
MEASURED_TAB = tab_of([release("26.14.0"), release("26.13.1"), release("26.13.0"), *MEASURED_INDEX])
# What a server answers for a file it does not serve.
MISSING = (404, "<html>Not Found</html>")


class Fetcher:
    """curl as a scripted runner, answering per file and per the question curl was asked.

    `files` maps an index's name to (HTTP status, body); by default index.tab and index.json both
    list `MEASURED_INDEX`, so a reader that asked index.json would find an answer there. With
    `--write-out`, the status follows the body as curl writes it; with `-f` instead, an HTTP
    error is curl's exit 22 and no body, as curl does. `code` fails curl.
    """

    def __init__(
        self,
        body: Any = None,
        code: int = 0,
        stderr: str = "",
        files: Optional[Dict[str, Tuple[int, str]]] = None,
    ) -> None:
        listed = MEASURED_INDEX if body is None else body
        self.files = files or {
            "index.tab": (200, tab_of(listed)),
            "index.json": (200, json.dumps(listed)),
        }
        self.code = code
        self.stderr = stderr
        self.calls: List[Tuple[List[str], str]] = []

    def asked(self) -> List[str]:
        """The file each call fetched, in order."""
        # A list comprehension over the recorded `url = "..."` lines.
        return [stdin.rstrip('"\n').rpartition("/")[2] for _, stdin in self.calls]

    def __call__(
        self, argv: List[str], timeout: int = 0, stdin_text: Optional[str] = None, **_: Any
    ) -> Tuple[int, str, str]:
        del timeout
        if argv[0] != nvm_mirror.CURL:
            raise AssertionError("asked {}, which no fixture answers".format(argv[0]))
        self.calls.append((list(argv), stdin_text or ""))
        if self.code:
            return self.code, "", self.stderr
        name = (stdin_text or "").rstrip('"\n').rpartition("/")[2]
        status, body = self.files.get(name, MISSING)
        if "--write-out" in argv:
            return 0, body + "\n" + str(status), ""
        if "-sfL" in argv and status >= 400:
            return 22, "", "curl: (22) The requested URL returned error: {}".format(status)
        return 0, body, ""


class Redaction(unittest.TestCase):
    def test_a_token_in_the_url_is_redacted_and_the_rest_kept(self) -> None:
        self.assertEqual(nvm_mirror.redact(MIRROR), REDACTED)
        plain = "https://nodejs.example.com/dist/"
        self.assertEqual(nvm_mirror.redact(plain), plain)
        self.assertEqual(nvm_mirror.redact("https://host/dist/?sig=abc"), "https://host/dist/?***")
        # The same cases NodeMirrorModelTests checks the window's redaction against.
        self.assertEqual(
            nvm_mirror.redact("https://user:pass@host.example.com/a/@b/"),
            "https://***@host.example.com/a/@b/",
        )

    def test_any_text_naming_the_secret_is_scrubbed(self) -> None:
        text = "curl: (22) for {} as token:{}".format(MIRROR, SECRET)
        self.assertNotIn(SECRET, nvm_mirror.scrub(text, MIRROR))

    def test_the_credential_splits_from_the_url_and_back(self) -> None:
        self.assertEqual(nvm_mirror.split_credential(MIRROR), (BARE, CREDENTIAL))
        self.assertEqual(nvm_mirror.split_credential(BARE), (BARE, ""))
        self.assertEqual(nvm_mirror.with_credential(BARE, CREDENTIAL), MIRROR)
        self.assertEqual(nvm_mirror.with_credential(BARE, ""), BARE)

    def test_the_app_and_the_helper_name_the_same_item_and_placeholder(self) -> None:
        app = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app")
        sources = {
            name: open(os.path.join(app, "Sources", *name.split("/"))).read()
            for name in (
                "Downtimer/MirrorCredential.swift",
                "DowntimerInventory/KeychainCredential.swift",
            )
        }
        for name, source in sources.items():
            for value in (nvm_mirror.KEYCHAIN_SERVICE, nvm_mirror.KEYCHAIN_ACCOUNT):
                self.assertIn('"{}"'.format(value), source, name)
        app_source = sources["Downtimer/MirrorCredential.swift"]
        self.assertIn('"{}"'.format(nvm_mirror.CREDENTIAL_PLACEHOLDER), app_source)
        helper = sources["DowntimerInventory/KeychainCredential.swift"]
        self.assertIn("noItem: Int32 = {}".format(nvm_mirror.HELPER_NO_ITEM), helper)
        self.assertIn("unreadable: Int32 = {}".format(nvm_mirror.HELPER_UNREADABLE), helper)
        with open(os.path.join(app, "Sources", "DowntimerInventory", "main.swift")) as handle:
            self.assertIn('"{}"'.format(nvm_mirror.HELPER_ARGUMENT), handle.read())

    def test_a_value_nvm_would_refuse_is_refused(self) -> None:
        for bad in (
            "ftp://host/dist",
            "https://host/a b",
            "not a url",
            "https://host/$(x)",
            "https://host/dist/?sig=abc",
        ):
            self.assertTrue(nvm_mirror.refusal(bad), bad)
        self.assertEqual(nvm_mirror.refusal(MIRROR), "")


class TheIndex(unittest.TestCase):
    def test_the_url_goes_to_curl_on_stdin_and_redirects_are_followed(self) -> None:
        fetcher = Fetcher()
        releases, error = nvm_mirror.fetch_index(MIRROR, fetcher)
        self.assertEqual((len(releases), error), (len(MEASURED_INDEX), ""))
        ((argv, stdin),) = fetcher.calls
        # nvm's `${MIRROR}/index.tab` unnormalized: this mirror ends in a slash, so two of them.
        self.assertEqual(stdin, 'url = "{}/index.tab"\n'.format(MIRROR))
        self.assertTrue(MIRROR.endswith("/"), "the fixture must exercise the slash")
        self.assertIn("-sL", argv, "-L follows the mirror's 302 to its signed CDN URL")
        self.assertIn("--compressed", argv, "nvm_download's encoding, which a proxy keys on")
        self.assertNotIn("--location-trusted", argv, "credentials stay with the mirror's host")
        self.assertFalse([word for word in argv if SECRET in word], "no token in any argv")

    def test_index_tab_is_parsed_by_column_as_nvm_reads_it(self) -> None:
        releases, why = nvm_mirror.parse_tab(MEASURED_TAB)
        self.assertEqual(why, "")
        self.assertEqual(releases[0], ("26.14.0", ["osx-arm64-tar", "osx-x64-tar"]))
        self.assertEqual(len(releases), 7, "the header is not a release")
        for broken in ("<html>Not Found</html>\n", TAB_HEADER.replace("files", "npm") + "\n"):
            self.assertEqual(nvm_mirror.parse_tab(broken)[0], [], broken)

    def test_a_mirror_without_index_tab_is_unknown_and_refused(self) -> None:
        # nvm downloads index.tab with --fail: without one it can resolve no version, so the
        # index.json beside it backs no command and is never asked.
        support = tempfile.mkdtemp(prefix="dt-nvm-mirror-")
        self.addCleanup(shutil.rmtree, support)
        fetcher = Fetcher(
            files={"index.tab": MISSING, "index.json": (200, json.dumps(MEASURED_INDEX))}
        )
        read = nvm_mirror.read_index(MIRROR, support, 3600, NO_RETRY, fetcher, ARM)
        self.assertEqual((read["newest"], read["newest_by_line"]), ("", {}))
        self.assertTrue(read["error"].startswith(nvm_mirror.NO_INDEX_TAB), read["error"])
        self.assertIn(
            "the mirror has no index.tab, the file nvm reads, so `nvm install <version>` cannot "
            "resolve a version from it",
            read["error"],
        )
        self.assertNotIn(SECRET, read["error"])
        self.assertEqual(fetcher.asked(), ["index.tab"], "a 404 is an answer, not retried")
        self.assertFalse(os.path.exists(os.path.join(support, nvm_mirror.CACHE_FILENAME)))
        accepted, said = nvm_mirror.verify(MIRROR, fetcher, ARM)
        self.assertFalse(accepted)
        self.assertTrue(said.startswith(nvm_mirror.NO_INDEX_TAB), said)
        self.assertNotIn(SECRET, said)
        self.assertNotIn("index.json", fetcher.asked())

    def test_any_other_index_tab_failure_is_unknown_and_never_index_json(self) -> None:
        listed = (200, json.dumps(MEASURED_INDEX))
        for answer in ((500, "upstream timeout"), (403, "denied"), (200, "<html>login</html>")):
            fetcher = Fetcher(files={"index.tab": answer, "index.json": listed})
            read = nvm_mirror.read_index(MIRROR, "", 3600, NO_RETRY, fetcher, ARM)
            self.assertEqual((read["newest"], read["newest_by_line"]), ("", {}), answer)
            self.assertIn(REDACTED, read["error"], answer)
            self.assertNotIn(SECRET, read["error"], answer)
            self.assertNotIn("index.json", fetcher.asked(), answer)
            accepted, said = nvm_mirror.verify(MIRROR, fetcher, ARM)
            self.assertFalse(accepted, answer)
            self.assertNotIn(SECRET, said, answer)

    def test_an_earlier_schemas_cache_is_not_served(self) -> None:
        # Entries before schema 4 may be index.json answers, or answers to a request nvm does
        # not make (its slash normalized, no --compressed), which a proxy can answer differently.
        support = tempfile.mkdtemp(prefix="dt-nvm-mirror-")
        self.addCleanup(shutil.rmtree, support)
        key = nvm_mirror.cache_key(MIRROR, "osx-arm64-tar")
        entry = {"newest_by_line": {"26": "26.12.1"}, "fetched_epoch": 2**40, "fetched_utc": ""}
        with open(os.path.join(support, nvm_mirror.CACHE_FILENAME), "w") as handle:
            json.dump({"schema": nvm_mirror.CACHE_SCHEMA - 1, "mirrors": {key: entry}}, handle)
        fetcher = Fetcher(files={"index.tab": (200, MEASURED_TAB)})
        read = nvm_mirror.read_index(MIRROR, support, 3600, NO_RETRY, fetcher, ARM)
        self.assertEqual((read["served"], read["newest"]), ("fetched", "26.14.0"))

    def test_index_tab_answers_over_index_json_as_nvm_reads_it(self) -> None:
        # The measured case: index.json stops at 26.12.1, index.tab lists 26.14.0.
        fetcher = Fetcher(
            files={
                "index.tab": (200, MEASURED_TAB),
                "index.json": (200, json.dumps(MEASURED_INDEX)),
            }
        )
        read = nvm_mirror.read_index(MIRROR, "", 3600, NO_RETRY, fetcher, ARM)
        self.assertEqual((read["error"], read["newest"]), ("", "26.14.0"))
        self.assertEqual(read["newest_by_line"]["26"], "26.14.0")
        self.assertEqual(fetcher.asked(), ["index.tab"], "index.json is never asked")

    def test_the_newest_on_each_line_with_this_macs_tarball(self) -> None:
        releases, _ = nvm_mirror.parse_tab(MEASURED_TAB)
        by_line, error = nvm_mirror.newest_by_line(releases, "osx-arm64-tar")
        self.assertEqual((by_line, error), ({"26": "26.14.0", "24": "24.18.0"}, ""))
        by_line, _ = nvm_mirror.newest_by_line(releases, "osx-x64-tar")
        self.assertEqual(by_line["27"], "27.0.0")

    def test_apple_silicon_takes_the_x64_tarball_where_nvm_does(self) -> None:
        # nvm_get_download_slug fetches darwin-x64 on arm64 below 14.17.0 and on 15.x.
        old = [
            ("16.0.0", ["osx-x64-tar"]),
            ("15.14.0", ["osx-x64-tar"]),
            ("14.17.0", ["osx-arm64-tar", "osx-x64-tar"]),
            ("14.16.1", ["osx-x64-tar"]),
        ]
        by_line, _ = nvm_mirror.newest_by_line(old, "osx-arm64-tar")
        self.assertEqual(by_line, {"15": "15.14.0", "14": "14.17.0"})

    def test_an_index_read_is_cached_without_the_url(self) -> None:
        support = tempfile.mkdtemp(prefix="dt-nvm-mirror-")
        self.addCleanup(shutil.rmtree, support)
        fetcher = Fetcher()
        first = nvm_mirror.read_index(MIRROR, support, 3600, NO_RETRY, fetcher, ARM)
        second = nvm_mirror.read_index(MIRROR, support, 3600, NO_RETRY, fetcher, ARM)
        self.assertEqual((first["served"], second["served"]), ("fetched", "cache"))
        self.assertEqual(second["newest_by_line"]["26"], "26.12.1")
        self.assertEqual(len(fetcher.calls), 1)
        with open(os.path.join(support, nvm_mirror.CACHE_FILENAME)) as handle:
            self.assertNotIn(SECRET, handle.read())

    def test_an_unreadable_mirror_says_why_redacted(self) -> None:
        fetcher = Fetcher(files={"index.tab": (401, "unauthorized")})
        read = nvm_mirror.read_index(MIRROR, "", 3600, NO_RETRY, fetcher, ARM)
        self.assertEqual(read["newest_by_line"], {})
        self.assertIn("401", read["error"])
        self.assertIn(REDACTED, read["error"])
        self.assertNotIn(SECRET, read["error"])

    def test_the_settings_window_hears_the_newest_or_the_refusal(self) -> None:
        accepted, said = nvm_mirror.verify(MIRROR, Fetcher(), ARM)
        self.assertTrue(accepted)
        self.assertTrue(said.startswith("verified: newest 26.12.1 for macOS arm64"), said)
        self.assertTrue(said.endswith("index.tab - the mirror's index.tab, which nvm reads"), said)
        self.assertNotIn(SECRET, said)
        accepted, said = nvm_mirror.verify(MIRROR, Fetcher(body=[release("26.1.0", ["linux"])]))
        self.assertFalse(accepted)
        self.assertIn("no release with", said)
        accepted, said = nvm_mirror.verify(MIRROR, Fetcher(code=6))
        self.assertFalse(accepted)
        self.assertNotIn(SECRET, said)

    def test_verify_mirror_reads_the_url_from_stdin(self) -> None:
        output = io.StringIO()
        fetched = (nvm_mirror.parse_tab(tab_of(MEASURED_INDEX))[0], "")
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                unittest.mock.patch.object(nvm_mirror, "fetch_index", return_value=fetched)
            )
            stack.enter_context(
                unittest.mock.patch.object(nvm_mirror.platform, "machine", return_value=ARM)
            )
            stack.enter_context(unittest.mock.patch("sys.stdin", io.StringIO(MIRROR + "\n")))
            stack.enter_context(contextlib.redirect_stdout(output))
            code = dependencies.main(["--verify-mirror"])
        self.assertEqual(code, 0)
        self.assertIn("verified: newest 26.12.1", output.getvalue())
        self.assertNotIn(SECRET, output.getvalue())


class Precedence(unittest.TestCase):
    """The setting, then the login shell's export, then none."""

    def shell(self, mirror_line: str) -> Any:
        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del timeout
            self.assertEqual(tuple(argv), cli_tools.LOGIN_SHELL_PATH_ARGV)
            return 0, "welcome\n{}\n/usr/bin:/bin\n".format(mirror_line), ""

        return runner

    def setUp(self) -> None:
        patcher = unittest.mock.patch.object(cli_tools, "_login_shell_mirror", None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_setting_outranks_the_login_shell(self) -> None:
        config = {
            "autopkg": {"nvm_nodejs_org_mirror": BARE, "nvm_nodejs_org_mirror_credential": True}
        }
        runner = self.shell("NVM_NODEJS_ORG_MIRROR=https://shell.example.com/node/")
        self.assertEqual(
            cli_tools.configured_mirror(config, runner),
            (PLACEHOLDER_MIRROR, nvm_mirror.SOURCE_PREFERENCE),
        )

    def test_a_setting_holding_its_own_credential_is_refused_for_reads_and_commands(self) -> None:
        config = {"autopkg": {"nvm_nodejs_org_mirror": MIRROR}}
        named, source = cli_tools.configured_mirror(config, self.shell("NVM_NODEJS_ORG_MIRROR="))
        self.assertEqual((named, source), (PLACEHOLDER_MIRROR, nvm_mirror.SOURCE_PREFERENCE))
        manager = {"mirror": REDACTED, "mirror_source": source}
        self.assertEqual(
            cli_tools.mirror_for_record(manager, config, credential=lambda: (CREDENTIAL, "")),
            ("", nvm_mirror.PLAINTEXT_REFUSAL),
        )
        self.assertIsNone(cli_tools.command_mirror_for_record(manager, config))

    def test_an_unreadable_keychain_reads_no_index(self) -> None:
        config = {
            "autopkg": {"nvm_nodejs_org_mirror": BARE, "nvm_nodejs_org_mirror_credential": True}
        }
        manager = {"mirror": REDACTED, "mirror_source": nvm_mirror.SOURCE_PREFERENCE}
        raw, why = cli_tools.mirror_for_record(
            manager, config, credential=lambda: ("", "errSecInteractionNotAllowed")
        )
        self.assertEqual((raw, why), ("", "errSecInteractionNotAllowed"))
        self.assertEqual(
            cli_tools.mirror_for_record(manager, config, credential=lambda: (CREDENTIAL, "")),
            (MIRROR, ""),
        )

    def test_the_helper_hands_the_credential_on_stdout_and_its_failures_by_status(self) -> None:
        asked: List[List[str]] = []

        def helper(code: int, stdout: str, stderr: str = "") -> Any:
            def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
                del timeout
                asked.append(list(argv))
                return code, stdout, stderr

            return runner

        self.assertEqual(
            nvm_mirror.read_keychain_credential("/h", helper(0, CREDENTIAL + "\n")),
            (CREDENTIAL, ""),
        )
        self.assertEqual(asked[0], ["/h", nvm_mirror.HELPER_ARGUMENT])
        none, why = nvm_mirror.read_keychain_credential("/h", helper(nvm_mirror.HELPER_NO_ITEM, ""))
        self.assertEqual(none, "")
        self.assertIn("no nvm mirror credential", why)
        none, why = nvm_mirror.read_keychain_credential(
            "/h", helper(nvm_mirror.HELPER_UNREADABLE, "", "errSecAuthFailed")
        )
        self.assertEqual(none, "")
        self.assertIn("errSecAuthFailed", why)
        self.assertTrue(nvm_mirror.read_keychain_credential("", helper(0, CREDENTIAL))[1])

    def test_the_login_shell_answers_when_the_setting_is_empty(self) -> None:
        shell = "https://shell.example.com/node/"
        runner = self.shell("NVM_NODEJS_ORG_MIRROR=" + shell)
        self.assertEqual(
            cli_tools.configured_mirror({"autopkg": {}}, runner),
            (shell, nvm_mirror.SOURCE_LOGIN_SHELL),
        )
        order, _ = cli_tools.shell_search_path(runner)
        self.assertEqual(order, ["/usr/bin", "/bin"], "PATH is still the last line")

    def test_neither_is_none(self) -> None:
        self.assertEqual(
            cli_tools.configured_mirror({}, self.shell("NVM_NODEJS_ORG_MIRROR=")), ("", "")
        )

    def test_only_the_line_before_path_is_read(self) -> None:
        # A dotfile printing the variable's name earlier is not the shell's export.
        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del argv, timeout
            return 0, "NVM_NODEJS_ORG_MIRROR=https://dotfile/\nwelcome\n/usr/bin\n", ""

        self.assertEqual(cli_tools.configured_mirror({}, runner), ("", ""))

    def test_the_preference_is_declared_under_the_cli_section(self) -> None:
        self.assertEqual(
            dtconfig.PREFERENCE_KEY_MAP["NvmNodejsOrgMirror"], ("autopkg", "nvm_nodejs_org_mirror")
        )
        self.assertEqual(dtconfig.setting({}, "autopkg", "nvm_nodejs_org_mirror"), "")


class TheMirrorDecides(test_version_managers.Fixture):
    """Through `apply_mirror_index` and the rows, with the mirror from the setting."""

    def setUp(self) -> None:
        super().setUp()
        self.support = os.path.join(self.home, "support")
        os.makedirs(self.support)
        self.config: Dict[str, Any] = {
            "autopkg": {"nvm_nodejs_org_mirror": BARE, "nvm_nodejs_org_mirror_credential": True},
            "retry": NO_RETRY,
        }
        # The keychain seam: what the inventory helper would read, never the real keychain.
        self.keychain: Tuple[str, str] = (CREDENTIAL, "")
        for target in ("resolvable_override_stems", "read_autopkg_preferences"):
            patcher = unittest.mock.patch.object(resolutions, target, return_value={})
            patcher.start()
            self.addCleanup(patcher.stop)

    def mirrored(self, version: str, fetcher: Optional[Fetcher] = None) -> List[cli_tools.CliTool]:
        tools = []
        for name in ("node", "npm"):
            entry = test_version_managers.typed_fixtures.cli_tool(
                name=name,
                path=os.path.join(self.bin, name),
                version=version,
                version_source="path-token",
            )
            self.assertTrue(
                cli_tools.take_manager_owner(
                    entry,
                    self.lookup(),
                    self.home,
                    lambda: cli_tools.configured_mirror(self.config),
                )
            )
            tools.append(entry)
        tools[0]["upstream_version"] = "26.14.0"
        tools[0]["upstream_source"] = cli_tools.UPSTREAM_FROM_CHECK_OUTPUT
        cli_tools.apply_mirror_index(
            tools,
            self.config,
            self.support,
            fetcher or Fetcher(),
            ARM,
            credential=lambda: self.keychain,
        )
        return tools

    def rows(self, tools: List[cli_tools.CliTool]) -> Tuple[List[resolutions.Resolution], str]:
        inventory = json.dumps(
            {
                "schema": cli_tools.INVENTORY_SCHEMA,
                "search_path": [resolutions.CLI_INSTALL_DIR_DEFAULT, self.bin],
                "tools": tools,
            }
        )
        with open(os.path.join(self.support, cli_tools.INVENTORY_FILENAME), "w") as handle:
            handle.write(inventory)
        status = os.path.join(self.support, "status.json")
        return resolutions.resolve_cli_tools(status, config=self.config), inventory

    def assert_secret_in_no_field(self, rows: List[resolutions.Resolution], inventory: str):
        self.assertNotIn(SECRET, inventory, "the published inventory records the mirror redacted")
        for row in rows:
            for field in ("title", "detail", "command_note"):
                self.assertNotIn(SECRET, str(row[field]), field)
            for entry in row["items"]:
                self.assertNotIn(SECRET, entry["name"])
                self.assertNotIn(SECRET, entry["command"], "the command carries the placeholder")
        with open(os.path.join(self.support, nvm_mirror.CACHE_FILENAME)) as handle:
            self.assertNotIn(SECRET, handle.read())

    def node_row(self, rows: List[resolutions.Resolution], title: str) -> resolutions.Resolution:
        (row,) = [row for row in rows if title in row["title"]]
        return row

    def test_behind_on_the_mirror_blocks_with_the_mirror_in_the_command(self) -> None:
        tools = self.mirrored("26.12.0")
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_BEHIND)
        self.assertEqual(
            (tools[0]["upstream_version"], tools[0]["upstream_source"]),
            ("26.12.1", nvm_mirror.UPSTREAM_SOURCE),
        )
        manager = tools[0]["manager"]
        assert manager is not None
        self.assertEqual((manager["mirror"], manager["recipe_version"]), (REDACTED, "26.14.0"))
        rows, inventory = self.rows(tools)
        row = self.node_row(rows, "behind within the line")
        self.assertTrue(row["blocks_light"])
        (entry,) = row["items"]
        for figure in ("26.12.0", "26.12.1", REDACTED, "nodejs.org states 26.14.0"):
            self.assertIn(figure, entry["name"])
        install = shlex.split(entry["command"])
        self.assertIn("NVM_NODEJS_ORG_MIRROR=" + PLACEHOLDER_MIRROR, install)
        self.assertEqual(install[install.index("install") + 1], "26.12.1")
        self.assert_secret_in_no_field(rows, inventory)

    def test_installed_newer_than_the_mirror_is_not_behind_and_says_so(self) -> None:
        tools = self.mirrored("26.13.1")
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_CURRENT)
        rows, inventory = self.rows(tools)
        self.assertFalse([row for row in rows if row["blocks_light"]])
        row = self.node_row(rows, "a version manager keeps differ")
        (entry,) = row["items"]
        self.assertIn("newer than the newest 26.x the mirror's index lists, 26.12.1", entry["name"])
        self.assertIn("nodejs.org states 26.14.0", entry["name"])
        self.assertEqual(entry["command"], "")
        self.assert_secret_in_no_field(rows, inventory)

    def test_index_tab_newer_than_index_json_makes_the_installed_copy_behind(self) -> None:
        # Measured: 26.13.1 installed, index.json's newest 26.12.1, index.tab's 26.14.0. Read
        # from index.json, 26.13.1 was "newer than your mirror"; nvm would install 26.14.0.
        files = {"index.tab": (200, MEASURED_TAB), "index.json": (200, json.dumps(MEASURED_INDEX))}
        tools = self.mirrored("26.13.1", Fetcher(files=files))
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_BEHIND)
        self.assertEqual(tools[0]["upstream_version"], "26.14.0")
        manager = tools[0]["manager"]
        assert manager is not None
        self.assertEqual(manager["mirror_note"], "")
        rows, inventory = self.rows(tools)
        (entry,) = self.node_row(rows, "behind within the line")["items"]
        self.assertIn("the mirror's index.tab, which nvm reads, at " + REDACTED, entry["name"])
        install = shlex.split(entry["command"])
        self.assertEqual(install[install.index("install") + 1], "26.14.0")
        self.assert_secret_in_no_field(rows, inventory)

    def test_a_newer_line_on_the_mirror_is_an_optional_move(self) -> None:
        index = [release("28.1.0"), *MEASURED_INDEX]
        tools = self.mirrored("26.12.1", Fetcher(body=index))
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_CURRENT)
        rows, inventory = self.rows(tools)
        row = self.node_row(rows, "newer release line on your mirror")
        self.assertFalse(row["blocks_light"])
        (entry,) = row["items"]
        words = shlex.split(entry["command"])
        self.assertIn("NVM_NODEJS_ORG_MIRROR=" + PLACEHOLDER_MIRROR, words)
        self.assertEqual(words[words.index("install") + 1], "28.1.0")
        self.assertIn("alias", words)
        self.assert_secret_in_no_field(rows, inventory)

    def test_an_unreadable_mirror_is_unknown_and_never_nodejs_orgs_figure(self) -> None:
        tools = self.mirrored("26.12.0", Fetcher(files={"index.tab": (401, "unauthorized")}))
        self.assertEqual(
            (tools[0]["currency"], tools[0]["upstream_version"]), (cli_tools.CURRENCY_UNKNOWN, "")
        )
        rows, inventory = self.rows(tools)
        self.assertFalse([row for row in rows if row["blocks_light"]])
        row = self.node_row(rows, "mirror could not be compared")
        self.assertIn("401", row["items"][0]["name"])
        self.assertFalse([entry for entry in row["items"] if entry["command"]])
        self.assertNotIn(SECRET, inventory)

    def test_a_new_token_is_used_and_another_host_gets_no_command(self) -> None:
        tools = self.mirrored("26.12.0")
        # A rotated token changes the keychain alone, so the command is the same placeholder.
        self.keychain = ("token:rotated-token", "")
        rows, _ = self.rows(tools)
        (entry,) = self.node_row(rows, "behind within the line")["items"]
        self.assertIn("NVM_NODEJS_ORG_MIRROR=" + PLACEHOLDER_MIRROR, shlex.split(entry["command"]))
        self.config["autopkg"]["nvm_nodejs_org_mirror"] = "https://elsewhere.corp.example.com/n/"
        rows, _ = self.rows(tools)
        self.assertFalse([row for row in rows if row["blocks_light"]])
        commands = [entry["command"] for row in rows for entry in row["items"]]
        self.assertFalse([command for command in commands if "nvm install" in command])

    def test_a_login_shells_mirror_is_left_to_the_shell_the_command_is_pasted_into(self) -> None:
        self.config["autopkg"] = {}
        with unittest.mock.patch.object(cli_tools, "_login_shell_mirror", MIRROR):
            tools = self.mirrored("26.12.0")
            rows, inventory = self.rows(tools)
        (entry,) = self.node_row(rows, "behind within the line")["items"]
        self.assertIn("nvm install 26.12.1", entry["command"])
        self.assertNotIn("NVM_NODEJS_ORG_MIRROR", entry["command"])
        self.assertIn(REDACTED, entry["name"], "the masked mirror is still shown")
        self.assert_secret_in_no_field(rows, inventory)

    def test_no_mirror_says_nodejs_org_and_names_the_setting(self) -> None:
        with unittest.mock.patch.object(cli_tools, "_login_shell_mirror", ""):
            self.config["autopkg"]["nvm_nodejs_org_mirror"] = ""
            rows, _ = self.rows(self.behind())
        row = self.node_row(rows, "behind within the line")
        self.assertIn(resolutions.NO_MIRROR_SENTENCE, row["detail"])
        self.assertIn("Settings → Dependencies", row["detail"])
        self.assertNotIn("NVM_NODEJS_ORG_MIRROR=", row["items"][0]["command"])

    def test_the_light_fails_over_exactly_what_the_row_closes(self) -> None:
        tools = self.mirrored("26.12.0")
        for entry in tools:
            entry["currency"] = entry["upstream_version"] = entry["upstream_source"] = ""

        def autopkg(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del timeout
            if argv[argv.index("--check") + 1] != "node.download":
                raise AssertionError("asked {}".format(argv))
            return 0, "{'Output': {'version': '26.14.0'}}", ""

        config = dict(
            self.config,
            # Another support directory, so the index the fixture read is not cached there.
            status_path=os.path.join(self.home, "light", "status.json"),
            tool_paths={"autopkg": "/usr/local/bin/autopkg"},
        )
        config["autopkg"] = dict(
            self.config["autopkg"],
            cli_currency_enabled=True,
            cache_dir=os.path.join(self.home, "c"),
        )
        fetcher = Fetcher()
        inventory = unittest.mock.patch.object(cli_tools, "inventory", return_value=tools)
        machine = unittest.mock.patch.object(nvm_mirror.platform, "machine", return_value=ARM)
        keychain = unittest.mock.patch.object(
            nvm_mirror, "read_keychain_credential", return_value=self.keychain
        )
        with inventory, machine, keychain, contextlib.redirect_stdout(io.StringIO()):
            _, stale, _ = checks_autopkg.survey_cli_tools(
                config,
                {},
                cast(munki_managed.ManagedIndex, {}),
                dtcommon.stage_mark(),
                autopkg,
                fetcher=fetcher,
            )
        self.assertEqual([entry["name"] for entry in stale], ["node"])
        self.assertEqual(len(fetcher.calls), 1)

    def test_no_file_the_daemon_writes_holds_the_secret(self) -> None:
        """Every artifact a run writes, scanned for the raw credential: the inventory, the
        mirror's index cache, status.json and resolutions.json, published as a light does."""
        scene = recheck_scenes.Scene(os.path.join(self.home, "scene"))
        scene.config["autopkg"].update(self.config["autopkg"])
        scene.config["autopkg"]["cli_currency_enabled"] = True
        scene.config["retry"] = NO_RETRY
        tools = self.mirrored("26.12.0")
        for entry in tools:
            entry["currency"] = entry["upstream_version"] = entry["upstream_source"] = ""

        def autopkg(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del argv, timeout
            return 0, "{'Output': {'version': '26.14.0'}}", ""

        fetcher = Fetcher()
        with contextlib.ExitStack() as stack:
            stack.enter_context(scene.isolated())

            def run(argv: Any, *arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
                # No receipt owns a file in nvm's tree, which is what pkgutil answers for one.
                if list(argv)[1:2] == ["--file-info"]:
                    return 0, "", ""
                return scene.run(argv, *arguments, **keywords)

            stack.enter_context(unittest.mock.patch.object(dtcommon, "run", run))
            for target, attribute, value in (
                (cli_tools, "inventory", unittest.mock.Mock(return_value=tools)),
                (nvm_mirror.platform, "machine", unittest.mock.Mock(return_value=ARM)),
                (
                    nvm_mirror,
                    "read_keychain_credential",
                    unittest.mock.Mock(return_value=self.keychain),
                ),
            ):
                stack.enter_context(unittest.mock.patch.object(target, attribute, value))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            surveyed, _, _ = checks_autopkg.survey_cli_tools(
                scene.config,
                {},
                cast(munki_managed.ManagedIndex, {}),
                dtcommon.stage_mark(),
                autopkg,
                fetcher=fetcher,
            )
            cli_tools.publish(
                scene.support, surveyed, [resolutions.CLI_INSTALL_DIR_DEFAULT, self.bin]
            )
            scene.publish_light_view()
        # The credential was used where it belongs, the fetch, so the scan below means something.
        self.assertTrue([stdin for _, stdin in fetcher.calls if SECRET in stdin])
        written = []
        for directory, _, names in os.walk(scene.support):
            for name in names:
                path = os.path.join(directory, name)
                written.append(name)
                with open(path, "rb") as handle:
                    self.assertNotIn(SECRET.encode(), handle.read(), path)
        for expected in (
            cli_tools.INVENTORY_FILENAME,
            nvm_mirror.CACHE_FILENAME,
            resolutions.RESOLUTIONS_FILENAME,
        ):
            self.assertIn(expected, written)
        with open(scene.report_path) as report:
            self.assertIn(nvm_mirror.CREDENTIAL_PLACEHOLDER, report.read())


if __name__ == "__main__":
    unittest.main()
