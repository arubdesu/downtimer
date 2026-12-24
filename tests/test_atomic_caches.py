"""Every file the daemon writes lands whole or not at all.

The artifacts the app reads were made atomic first, because a torn read there rendered as an
empty window. The recreatable caches were left writing in place: their readers treat a corrupt
file as a miss, so a torn write cost a refetch rather than a verdict. It was still avoidable,
and it broke one thing that mattered more than a refetch - a body truncated under an intact
freshness sidecar is a sidecar vouching for bytes that are not there.

What is pinned here is the helper's promise (destination untouched and no debris on failure, a
reader never sees a prefix, the mode is the one asked for), the ordering of each body-and-sidecar
pair, each cache writer actually keeping that promise, and an AST walk that fails when a plain
write to a file reappears anywhere in the daemon.
"""

import ast
import errno
import json
import os
import stat
import tempfile
import threading
import unittest
import unittest.mock
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

import artifacts
import checks_apple
import checks_git
import cli_tools
import recipe_index

REAL_WRITE = os.write
OLD_DOCUMENT = b'{"generation": "old"}\n'
NO_RETRY: Dict[str, Any] = {
    "attempts_per_set": 1,
    "sets": 1,
    "initial_backoff_seconds": 0,
    "backoff_multiplier": 1,
    "pause_between_sets_seconds": 0,
}
FEED_URL = "https://sofafeed.example/v1/macos_data_feed.json"


def failing_after_first_write() -> Callable[[int, Any], int]:
    """An `os.write` that lands a few bytes and then reports the disk full - a partial write."""
    calls: List[int] = []

    def partial_then_full(descriptor: int, data: Any) -> int:
        calls.append(descriptor)
        if len(calls) == 1:
            return REAL_WRITE(descriptor, bytes(data[:4]))
        raise OSError(errno.ENOSPC, "No space left on device")

    return partial_then_full


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


class HelperLandsWholeOrNotAtAll(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-atomic-")
        self.target = os.path.join(self.directory, "cache.json")
        with open(self.target, "wb") as handle:
            handle.write(OLD_DOCUMENT)

    def test_a_write_that_fails_midway_leaves_the_destination_and_no_temp(self) -> None:
        with unittest.mock.patch.object(artifacts.os, "write", failing_after_first_write()):
            error = artifacts.write_atomically(self.target, b'{"generation": "new"}\n')
        self.assertIn("could not write", error)
        self.assertEqual(read_bytes(self.target), OLD_DOCUMENT)
        self.assertEqual(os.listdir(self.directory), ["cache.json"], "no temp file left behind")

    def test_a_failure_that_is_not_an_oserror_still_removes_the_temp(self) -> None:
        # Raised rather than reported, since it is not an I/O condition - but the temp file is
        # debris either way and the destination must not have moved.
        with unittest.mock.patch.object(artifacts.os, "fsync", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                artifacts.write_atomically(self.target, b"new")
        self.assertEqual(read_bytes(self.target), OLD_DOCUMENT)
        self.assertEqual(os.listdir(self.directory), ["cache.json"])

    def test_a_reader_during_the_write_sees_the_old_document_never_a_prefix(self) -> None:
        # One byte per os.write call, and a read of the destination between every pair: the
        # moment a truncating writer would expose a prefix is exactly where this looks.
        observed: List[bytes] = []

        def one_byte_at_a_time(descriptor: int, data: Any) -> int:
            observed.append(read_bytes(self.target))
            return REAL_WRITE(descriptor, bytes(data[:1]))

        new_document = b'{"generation": "new", "padding": "' + b"x" * 64 + b'"}\n'
        with unittest.mock.patch.object(artifacts.os, "write", one_byte_at_a_time):
            error = artifacts.write_atomically(self.target, new_document)
        self.assertEqual(error, "")
        self.assertEqual(len(observed), len(new_document), "short writes are carried through")
        self.assertEqual(set(observed), {OLD_DOCUMENT})
        self.assertEqual(read_bytes(self.target), new_document)

    def test_two_threads_writing_one_path_do_not_share_a_temp_file(self) -> None:
        # The lights fan out on threads. With the pid alone in the temp name, the second writer
        # truncates and renames the first one's temp file while the first is still writing it.
        first = b'{"writer": "first", "padding": "' + b"a" * 64 + b'"}\n'
        second = b'{"writer": "second"}\n'
        results: List[str] = []
        interleaved: List[bool] = []

        def interleaving_write(descriptor: int, data: Any) -> int:
            if interleaved:
                return REAL_WRITE(descriptor, data)
            interleaved.append(True)
            written = REAL_WRITE(descriptor, bytes(data[:8]))
            other = threading.Thread(
                target=lambda: results.append(artifacts.write_atomically(self.target, second))
            )
            other.start()
            other.join()
            return written

        with unittest.mock.patch.object(artifacts.os, "write", interleaving_write):
            results.append(artifacts.write_atomically(self.target, first))
        self.assertEqual(results, ["", ""])
        self.assertIn(read_bytes(self.target), (first, second))
        self.assertEqual(os.listdir(self.directory), ["cache.json"])

    def test_the_mode_is_the_one_asked_for_whatever_the_umask(self) -> None:
        previous_umask = os.umask(0o077)
        try:
            self.assertEqual(artifacts.write_atomically(self.target, b"default"), "")
            default_mode = stat.S_IMODE(os.stat(self.target).st_mode)
            private = os.path.join(self.directory, "private.json")
            self.assertEqual(artifacts.write_atomically(private, b"x", mode=0o600), "")
            private_mode = stat.S_IMODE(os.stat(private).st_mode)
        finally:
            os.umask(previous_umask)
        self.assertEqual(default_mode, artifacts.FILE_MODE)
        self.assertEqual(private_mode, 0o600)

    def test_text_is_written_as_utf8(self) -> None:
        self.assertEqual(artifacts.write_atomically(self.target, "caf" + chr(0xE9)), "")
        self.assertEqual(read_bytes(self.target), b"caf\xc3\xa9")

    def test_an_unencodable_document_is_reported_and_leaves_nothing(self) -> None:
        error = artifacts.write_json_atomically(self.target, {"handle": object()})
        self.assertIn("could not encode", error)
        self.assertEqual(read_bytes(self.target), OLD_DOCUMENT)
        self.assertEqual(os.listdir(self.directory), ["cache.json"])

    def test_publish_goes_through_the_same_writer(self) -> None:
        # One writer, so a property proven above is a property of every artifact too.
        with unittest.mock.patch.object(artifacts, "write_atomically", return_value="refused"):
            self.assertEqual(artifacts.publish(self.target, 1, {}), "refused")


def recording_writes() -> Tuple[List[str], Any]:
    """(paths in the order they were replaced, a patcher) around the real atomic writer."""
    order: List[str] = []
    real = artifacts.write_atomically

    def record(path: str, content: Any, mode: int = artifacts.FILE_MODE) -> str:
        order.append(os.path.basename(path))
        return real(path, content, mode)

    return order, unittest.mock.patch.object(artifacts, "write_atomically", record)


class BodyBeforeSidecar(unittest.TestCase):
    """A sidecar written before its body claims freshness for bytes that are not there yet."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-pairs-")
        self.quiet = unittest.mock.patch.object(artifacts.dtcommon, "log")
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def fetch_feed(self, cache_path: str) -> Optional[Dict[str, Any]]:
        response = {"status": 200, "body": '{"fresh": true}', "feed": {"fresh": True}, "etag": "e"}
        with unittest.mock.patch.object(
            checks_apple, "conditional_fetch", return_value=(response, None)
        ):
            feed, _, _ = checks_apple.fetch_sofa_feed(FEED_URL, cache_path, "sofa", NO_RETRY)
        return feed

    def test_each_sofa_feed_replaces_its_body_before_its_sidecar(self) -> None:
        for name in (checks_apple.SOFA_CACHE_NAME, checks_apple.BETA_CACHE_NAME):
            with self.subTest(feed=name):
                order, patcher = recording_writes()
                with patcher:
                    self.fetch_feed(os.path.join(self.directory, name))
                self.assertEqual(order, [name, name + checks_apple.CACHE_META_SUFFIX])

    def test_a_feed_body_that_does_not_land_leaves_the_old_pair_agreeing(self) -> None:
        cache_path = os.path.join(self.directory, checks_apple.SOFA_CACHE_NAME)
        sidecar_path = cache_path + checks_apple.CACHE_META_SUFFIX
        with open(cache_path, "w") as handle:
            handle.write('{"generation": "old"}')
        expired = {"fetched_epoch": 1, "source": FEED_URL, "etag": "old"}
        with open(sidecar_path, "w") as handle:
            json.dump(expired, handle)
        sidecar_before = read_bytes(sidecar_path)
        with unittest.mock.patch.object(artifacts.os, "write", failing_after_first_write()):
            self.fetch_feed(cache_path)
        self.assertEqual(read_bytes(cache_path), b'{"generation": "old"}')
        self.assertEqual(read_bytes(sidecar_path), sidecar_before, "no sidecar for a lost body")

    def fetch_index(self, cache_path: str) -> None:
        index = {"shortnames": {"Thing.download": ["com.example.download.Thing"]}}
        with unittest.mock.patch.object(recipe_index, "fetch_index", return_value=(index, None)):
            recipe_index.load_index(cache_path, NO_RETRY)

    def test_the_recipe_index_replaces_its_body_before_its_sentinel(self) -> None:
        cache_path = os.path.join(self.directory, "autopkg-search-index.json")
        order, patcher = recording_writes()
        with patcher:
            self.fetch_index(cache_path)
        self.assertEqual(
            order, ["autopkg-search-index.json", "autopkg-search-index.json.meta.json"]
        )

    def test_an_index_that_does_not_land_gets_no_sentinel(self) -> None:
        cache_path = os.path.join(self.directory, "autopkg-search-index.json")
        with unittest.mock.patch.object(artifacts.os, "write", failing_after_first_write()):
            self.fetch_index(cache_path)
        self.assertEqual(os.listdir(self.directory), [], "neither the index nor a sentinel")


class EveryCacheWriterKeepsThePromise(unittest.TestCase):
    """Each of the eight caches, failing mid-write, keeps the file it already had."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-caches-")
        self.quiet = unittest.mock.patch.object(artifacts.dtcommon, "log")
        self.quiet.start()
        self.addCleanup(self.quiet.stop)

    def writers(self) -> List[Tuple[str, str, Callable[[], Any]]]:
        """(label, file it writes, a call that writes it), one per cache the daemon keeps."""
        directory = self.directory
        feed = os.path.join(directory, checks_apple.SOFA_CACHE_NAME)
        index = os.path.join(directory, "autopkg-search-index.json")
        store = os.path.join(directory, checks_apple.STORE_VERSION_CACHE_NAME)
        # A partial record: the upstream cache reads a tool's name and figure and nothing else.
        tool = cast(cli_tools.CliTool, {"name": "gh", "version": "1.0", "upstream_version": "2.0"})

        def receipt_sweep() -> Any:
            with unittest.mock.patch.object(cli_tools, "receipts_token", return_value="t"):
                with unittest.mock.patch.object(
                    cli_tools.binary_version,
                    "receipts_from_boms",
                    return_value={"/p": ("1.2.3", "com.example.pkg")},
                ):
                    return cli_tools.receipt_versions(["/p"], directory)

        return [
            (
                "remote tips",
                checks_git.REMOTE_TIPS_FILENAME,
                lambda: checks_git.save_remote_tips(
                    directory, {"/r": ("abc", 1700000000, "origin HEAD")}
                ),
            ),
            (
                "recipe index",
                os.path.basename(index),
                lambda: recipe_index.write_index_file(index, {"shortnames": {}}),
            ),
            (
                "recipe index sentinel",
                os.path.basename(recipe_index.sentinel_path(index)),
                lambda: recipe_index.write_sentinel(index, FEED_URL, {"shortnames": {}}),
            ),
            (
                "sofa feed body",
                checks_apple.SOFA_CACHE_NAME,
                lambda: checks_apple.write_feed_cache(feed, '{"fresh": true}'),
            ),
            (
                "sofa feed sidecar",
                checks_apple.SOFA_CACHE_NAME + checks_apple.CACHE_META_SUFFIX,
                lambda: checks_apple.write_cache_meta(feed, FEED_URL, "e", False),
            ),
            (
                "app store lookup cache",
                checks_apple.STORE_VERSION_CACHE_NAME,
                lambda: checks_apple.write_store_cache(
                    store, "us", {"1": {"version": "2", "fetched_epoch": 1}}
                ),
            ),
            ("receipt versions", cli_tools.RECEIPT_CACHE_FILENAME, receipt_sweep),
            (
                "cli upstream versions",
                cli_tools.UPSTREAM_CACHE_FILENAME,
                lambda: cli_tools.save_upstream_cache(directory, [tool]),
            ),
        ]

    def test_a_failed_write_keeps_the_previous_cache_and_leaves_no_temp(self) -> None:
        for label, filename, write in self.writers():
            with self.subTest(cache=label):
                path = os.path.join(self.directory, filename)
                with open(path, "wb") as handle:
                    handle.write(OLD_DOCUMENT)
                with unittest.mock.patch.object(artifacts.os, "write", failing_after_first_write()):
                    write()
                self.assertEqual(read_bytes(path), OLD_DOCUMENT)
                debris = [name for name in os.listdir(self.directory) if ".tmp." in name]
                self.assertEqual(debris, [])
                os.unlink(path)

    def test_a_successful_write_replaces_the_previous_cache(self) -> None:
        # The other half: without it, a writer that never wrote anything would pass the above.
        for label, filename, write in self.writers():
            with self.subTest(cache=label):
                path = os.path.join(self.directory, filename)
                with open(path, "wb") as handle:
                    handle.write(OLD_DOCUMENT)
                write()
                self.assertNotEqual(read_bytes(path), OLD_DOCUMENT)
                os.unlink(path)


# A plain write somewhere in the daemon, and why it is not a cache that should be atomic. Keyed
# by module and innermost function rather than by line, so an unrelated edit does not move it.
DELIBERATELY_NOT_REPLACED = {
    "artifacts.py:write_atomically": "the helper itself: temp beside the target, then os.replace",
    "artifacts.py:state_lock": "a lock file; flock needs a descriptor and nothing is written",
    "artifacts.py:run_lock": "a lock file; flock needs a descriptor, and the holder's pid and "
    "start name the holder, and are never read to decide whether the lock is held",
    "churn.py:record": "append-only history under flock; parse_lines skips a torn last line",
    "dtcommon.py:open_log_file": "append-only log for a person to read, never parsed as data",
    "app_usage.py:write_atc_config": "private mkstemp file, closed before osqueryi is handed it",
    "osquery_client.py:open_session": "private mkstemp file, closed before osqueryi is handed it",
    "checks_apple.py:read_store_offers": "copies of the App Store's database into a private "
    "mkdtemp folder, read once and removed; never an artifact anybody else reads",
}
WRITE_FLAGS = ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC", "O_APPEND")
WRITE_MODE_LETTERS = "wax+"
# Modules whose `open` takes the path first and the mode second. Any other `.open` is a method -
# `pathlib.Path.open` above all - whose mode is its first argument.
MODULE_OPENERS = ("os", "io", "codecs", "builtins", "gzip", "bz2", "lzma")


class PlainWriteFinder(ast.NodeVisitor):
    """Every call that writes a file other than by replacing it, with the function it sits in."""

    def __init__(self, module: str) -> None:
        self.module = module
        self.functions: List[str] = []
        self.found: List[Tuple[str, int, str]] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802 - ast's spelling
        self.functions.append(node.name)
        self.generic_visit(node)
        self.functions.pop()

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802 - ast's spelling
        kind = self.write_kind(node)
        if kind:
            where = "{}:{}".format(self.module, self.functions[-1] if self.functions else "")
            self.found.append((where, node.lineno, kind))
        self.generic_visit(node)

    @staticmethod
    def write_kind(node: ast.Call) -> str:
        function = node.func
        name = getattr(function, "id", "") or getattr(function, "attr", "")
        owner = getattr(getattr(function, "value", None), "id", "")
        if owner == "os" and name == "open":
            flags = ast.unparse(node.args[1]) if len(node.args) > 1 else ""
            # Flags stored in a variable cannot be shown to be read-only, so they count too.
            if "O_" not in flags or any(flag in flags for flag in WRITE_FLAGS):
                return "os.open " + flags
            return ""
        if name in ("open", "fdopen"):
            is_method = isinstance(function, ast.Attribute) and owner not in MODULE_OPENERS
            position = 0 if is_method else 1
            mode: Optional[ast.expr] = node.args[position] if len(node.args) > position else None
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode = keyword.value
            if mode is None:
                return ""
            # A mode that is not a literal cannot be shown to be read-only, so it counts.
            if not isinstance(mode, ast.Constant) or not isinstance(mode.value, str):
                return "{} with mode {}".format(name, ast.unparse(mode))
            if any(letter in mode.value for letter in WRITE_MODE_LETTERS):
                return "{} {!r}".format(name, mode.value)
            return ""
        if name in ("write_text", "write_bytes"):
            return name
        if owner in ("json", "plistlib", "pickle", "marshal") and name == "dump":
            return owner + ".dump"
        if owner == "shutil" and name.startswith(("copy", "move")):
            return "shutil." + name
        if owner == "os" and name == "write":
            return "os.write"
        return ""


def plain_writes(sources: Optional[Dict[str, str]] = None) -> List[Tuple[str, int, str]]:
    """(module:function, line, kind) for every plain write in `sources`, or in daemon/."""
    if sources is None:
        daemon = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")
        sources = {}
        for name in sorted(os.listdir(daemon)):
            if name.endswith(".py"):
                with open(os.path.join(daemon, name)) as handle:
                    sources[name] = handle.read()
    found: List[Tuple[str, int, str]] = []
    for module, text in sources.items():
        finder = PlainWriteFinder(module)
        finder.visit(ast.parse(text))
        found.extend(finder.found)
    return found


class NothingWritesInPlace(unittest.TestCase):
    def test_every_write_in_the_daemon_is_atomic_or_named_with_its_reason(self) -> None:
        # An AST walk rather than a grep: the shape that tears is any write to a path a reader
        # knows, and it can be spelled as open, fdopen, os.open, pathlib or a dump to a handle.
        stray = [
            "{} line {}: {}".format(where, line, kind)
            for where, line, kind in plain_writes()
            if where not in DELIBERATELY_NOT_REPLACED
        ]
        self.assertEqual(stray, [], "write through artifacts.write_atomically instead")

    def test_every_exemption_is_still_needed(self) -> None:
        # An exemption that outlives its site is a hole waiting for the next write to fill it.
        sites = {where for where, _, _ in plain_writes()}
        self.assertEqual(sorted(set(DELIBERATELY_NOT_REPLACED) - sites), [])

    def test_the_finder_catches_each_spelling_of_a_plain_write(self) -> None:
        # An invariant test that cannot fail is not one, so the finder is tested on its own.
        source = (
            "def cache(path, payload, handle, mode, target):\n"
            "    open(path, 'w')\n"
            "    open(path, mode='ab')\n"
            "    open(path, mode)\n"
            "    io.open(path, 'r+')\n"
            "    os.fdopen(handle, 'w')\n"
            "    os.open(path, os.O_WRONLY | os.O_CREAT)\n"
            "    target.write_text(payload)\n"
            "    target.open('x')\n"
            "    pathlib.Path(path).open('w')\n"
            "    os.open(path, flags)\n"
            "    json.dump(payload, handle)\n"
            "    plistlib.dump(payload, handle)\n"
            "    shutil.copyfile(path, target)\n"
            "    os.write(handle, payload)\n"
        )
        found = plain_writes({"sample.py": source})
        self.assertEqual(len(found), 14, found)
        self.assertEqual({where for where, _, _ in found}, {"sample.py:cache"})

    def test_the_finder_leaves_reads_alone(self) -> None:
        source = (
            "def read(path, handle):\n"
            "    open(path)\n"
            "    open(path, 'rb')\n"
            "    os.open(path, os.O_RDONLY | os.O_NOFOLLOW)\n"
            "    os.fdopen(handle, 'rb')\n"
            "    pathlib.Path(path).open()\n"
            "    pathlib.Path(path).open('rb')\n"
            "    json.load(handle)\n"
        )
        self.assertEqual(plain_writes({"sample.py": source}), [])


if __name__ == "__main__":
    unittest.main()
