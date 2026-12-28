"""The suite's boundary with the Mac running it: what a test may spawn, and a fake that keeps to it.

A test that reads the developer's machine is not a test. Every child process starts in
`subprocess.Popen.__init__`, so the guard sits there: `run-tests.sh` runs the suite as
`python -m host_guard discover ...`, and an argv[0] outside SPAWNABLE raises before the child
exists. Refusals are counted as well as raised, and any refusal fails the run, because daemon code
catches broadly in a few places - one recipe's check, one light, a re-check's last resort - and a
refusal swallowed there must not leave a green suite behind it.

One module, guarded the same way: `python -m host_guard test_classification`. Plain
`python -m unittest` still runs every spawn unguarded, which is what a census of spawns wants.

`--jobs N` before `discover` spreads the suite's test classes over N worker processes, each
guarded the same way, handed one class at a time so a slow class never holds up a queue behind it.
A class is the unit because `setUpClass` builds the fixture templates its tests copy: splitting one
would build them twice. The suite is mostly waiting on git children, so it parallelizes: 103s in
one process, about 47s in three. A refusal in any worker fails the run, and a worker that dies
outright fails every class it had not finished rather than hanging the pool.

The operator's log directory is guarded apart from all of that, and in plain `unittest` too: a
test that runs `downtimer.main` opens `~/Library/Logs/Downtimer/all.log`, and every later test in
that process then logs fixture lines into the file the operator reads to explain a real run. An
audit hook, installed when this module is first imported, refuses any open for writing, mkdir or
rename under that directory. `python -m unittest discover` imports every test module before
running any test, and `test_host_guard` imports this one, so a whole-suite run is guarded from its
first test; a single module run plain is guarded only if it imports this module itself.

A second audit hook refuses any `os.listdir` or `os.scandir` below an Application Support root,
Containers or Group Containers, outside an `.app` bundle, while `app_leftovers.survey` or
`app_removal.compose` runs: a walk there listed `~/Library/Application Support/Google/Chrome` and
raised macOS 26's app-data prompt. `install` wraps both so every test of them is held to that;
`app_data_listings_refused` is the same check for a test that names its own roots.
"""

import concurrent.futures
import contextlib
import copy
import io
import multiprocessing
import os
import pwd
import subprocess
import sys
import time
import typing
import unittest
from typing import Any, Callable, Dict, Generator, Iterator, List, Sequence, Tuple, TypeVar

import agent_sessions
import app_leftovers
import app_removal
import cache_locations
import cli_removal
import dtcommon
import dtconfig
import munki_managed
import rosetta
import staged_updates
import system_extensions
from git_binary import GIT, XCRUN

JOBS_FLAG = "--jobs"
# The venv run-tests.sh runs its gates from: DOWNTIMER_VENV, or the repository's `.venv`.
RUFF = os.path.join(
    os.environ.get("DOWNTIMER_VENV")
    or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".venv"),
    "bin",
    "ruff",
)
# Every program the suite runs on purpose, and why. Anything else is the daemon asking the host
# a question a fixture was supposed to answer: `defaults`, `codesign`, `osqueryi`, `pkgutil`.
SPAWNABLE: Dict[str, str] = {
    GIT: "fixture repositories, and the daemon's git calls pointed at them",
    XCRUN: "git_binary asks it once which git the /usr/bin/git shim would run",
    "/bin/sh": "quoting tests round-trip a handed-over command through the shell that runs it",
    "/bin/bash": "test_release_script runs tools/release.sh and build.sh's early refusal against "
    "fixtures, and test_clean_mac_vm runs tools/clean_mac_vm.sh with no VM, with every program "
    "they would reach answered by a fake on PATH",
    "/bin/zsh": "test_release_script pastes a release's recovery file into an interactive zsh, the "
    "operator's shell, with every program it reaches a fake",
    "/usr/bin/csreq": "the docs audit compiles the PPPC profile's code requirements",
    RUFF: "the lint-gate test runs the gate from an unrelated directory",
    sys.executable: "the entry-point test runs resolutions.py through __main__, and the "
    "run-lock test holds a light's lock in a process it then kills",
}
# Modules whose tests take far longer than most: each release test runs the whole release script,
# two to three seconds, where most tests take well under one.
MODULE_WEIGHTS = {"test_release_script": 10}
REFUSED: List[str] = []
# A wrapped function keeps the type of the one it wraps.
Guarded = TypeVar("Guarded", bound=Callable[..., Any])
# Application Support roots, lowercased, that nothing may list below while a survey runs.
APP_DATA_ROOTS: List[str] = []
# Set by main(), so a test can tell "not guarded on purpose" from "the guard did not install".
GUARDED_RUN = False


class HostRefused(AssertionError):
    """An AssertionError, so the daemon's `except OSError` around a spawn cannot absorb it."""


def main(argv: List[str]) -> int:
    global GUARDED_RUN
    GUARDED_RUN = True
    install()
    jobs, argv = take_jobs(argv)
    # Named modules are run as named, serially: the workers only take what `discover` found.
    if jobs > 1 and "discover" in argv:
        return run_parallel(argv, jobs)
    program = unittest.main(module=None, argv=argv, exit=False)
    return report_refusals(REFUSED) or (0 if program.result.wasSuccessful() else 1)


def take_jobs(argv: List[str]) -> Tuple[int, List[str]]:
    """(`--jobs N`, argv without it); 1 when absent, so the serial path is the default."""
    if JOBS_FLAG not in argv:
        return 1, argv
    index = argv.index(JOBS_FLAG)
    return max(1, int(argv[index + 1])), argv[:index] + argv[index + 2 :]


def report_refusals(refused: List[str]) -> int:
    if not refused:
        return 0
    print("host_guard: {} host read(s) refused:".format(len(refused)), file=sys.stderr)
    for refusal in refused:
        print("    " + refusal, file=sys.stderr)
    return 1


def run_parallel(argv: List[str], jobs: int) -> int:
    """`discover` across `jobs` guarded workers, reported as unittest would."""
    start_dir, pattern, top_dir = discovery_arguments(argv)
    started = time.time()
    loader = unittest.TestLoader()
    discovered = loader.discover(start_dir, pattern, top_dir)
    classes: Dict[str, int] = {}
    # A module that fails to import arrives as a `_FailedTest`, which cannot be loaded again by
    # name in a worker; it runs here, where it reports the import error as a test error would.
    broken = unittest.TestSuite()
    for case in flatten(discovered):
        if type(case).__module__ == "unittest.loader":
            broken.addTest(case)
            continue
        name = "{}.{}".format(type(case).__module__, type(case).__qualname__)
        classes[name] = classes.get(name, 0) + 1
    outcomes = [run_suite(broken)] if broken.countTestCases() else []
    # Longest classes first, so the tail is short ones; the pool hands out one class at a time.
    order = sorted(classes, key=lambda name: (-expected_cost(name, classes[name]), name))
    context = multiprocessing.get_context("spawn")
    with concurrent.futures.ProcessPoolExecutor(jobs, context, worker_init) as pool:
        futures = {pool.submit(run_class, name): name for name in order}
        for future in concurrent.futures.as_completed(futures):
            try:
                outcomes.append(future.result())
            except Exception as error:  # pylint: disable=broad-except
                # BrokenProcessPool above all: a worker that died takes its class with it.
                outcomes.append(died(futures[future], error))
    return summarize(outcomes, time.time() - started)


def expected_cost(name: str, tests: int) -> int:
    """How long a class likely takes, in ordinary tests: its count times its module's weight."""
    return tests * MODULE_WEIGHTS.get(name.split(".", 1)[0], 1)


def discovery_arguments(argv: List[str]) -> Tuple[str, str, str]:
    """(start, pattern, top) from `-s`/`-p`/`-t` or their long forms, with unittest's defaults.

    Nothing promises the flags: absent, start is ".", the pattern `test*.py`, and top the start,
    as `unittest discover` has it.
    """
    found = {"-s": ".", "-p": "test*.py", "-t": ""}
    aliases = {"--start-directory": "-s", "--pattern": "-p", "--top-level-directory": "-t"}
    for index, part in enumerate(argv[:-1]):
        flag = aliases.get(part, part)
        if flag in found:
            found[flag] = argv[index + 1]
    return found["-s"], found["-p"], found["-t"] or found["-s"]


def flatten(suite: unittest.TestSuite) -> Iterator[unittest.TestCase]:
    for member in suite:
        if isinstance(member, unittest.TestSuite):
            yield from flatten(member)
        else:
            yield member


def worker_init() -> None:
    global GUARDED_RUN
    GUARDED_RUN = True
    install()


def run_class(name: str) -> Dict[str, Any]:
    """One test class, in a worker: its counts, its failure text and what it had refused."""
    return run_suite(unittest.defaultTestLoader.loadTestsFromName(name))


def run_suite(suite: unittest.TestSuite) -> Dict[str, Any]:
    stream = io.StringIO()
    refused_before = len(REFUSED)
    # The decorator TextTestRunner wraps its own stream in; the result writes through `writeln`.
    decorated = unittest.runner._WritelnDecorator(stream)  # pylint: disable=protected-access
    result = unittest.TextTestResult(decorated, True, 0)  # type: ignore[arg-type]
    suite.run(result)
    result.printErrors()
    return {
        "run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "skipped": len(result.skipped),
        "unexpected": len(result.unexpectedSuccesses),
        "text": stream.getvalue(),
        "refused": REFUSED[refused_before:],
    }


def died(name: str, error: BaseException) -> Dict[str, Any]:
    text = "{}\nERROR: {} - its worker died: {!r}\n".format("=" * 70, name, error)
    return {
        "run": 0,
        "failures": 0,
        "errors": 1,
        "skipped": 0,
        "unexpected": 0,
        "text": text,
        "refused": [],
    }


def summarize(outcomes: List[Dict[str, Any]], seconds: float) -> int:
    """unittest's closing lines, so `Ran N tests` and `OK`/`FAILED (...)` read as they always do."""
    # Sorted by text so the failures print in the same order whichever worker finished first.
    for outcome in sorted(outcomes, key=lambda outcome: str(outcome["text"])):
        sys.stderr.write(str(outcome["text"]))
    totals = {
        key: sum(int(outcome[key]) for outcome in outcomes)
        for key in ("run", "failures", "errors", "skipped", "unexpected")
    }
    sys.stderr.write("-" * 70 + "\nRan {} tests in {:.3f}s\n\n".format(totals["run"], seconds))
    # A list comprehension of `name=count` for every non-zero problem count, in unittest's order.
    problems = [
        "{}={}".format(label, totals[key])
        for key, label in (
            ("failures", "failures"),
            ("errors", "errors"),
            ("skipped", "skipped"),
            ("unexpected", "unexpected successes"),
        )
        if totals[key]
    ]
    failed = totals["failures"] or totals["errors"] or totals["unexpected"]
    word = "FAILED" if failed else "OK"
    sys.stderr.write(word + (" ({})".format(", ".join(problems)) if problems else "") + "\n")
    refused = [refusal for outcome in outcomes for refusal in outcome["refused"]]
    return report_refusals(refused) or (1 if failed else 0)


# Where light 3 looks for staged Squirrel updates under the guard: nowhere.
HOST_CACHES_REFUSED = "/nonexistent/host_guard/Library/Caches"
# Where light 3 reads the per-app Open using Rosetta choice under the guard: nowhere, so no app
# is set to Rosetta because the developer ticked the box on one.
HOST_LAUNCH_SERVICES_REFUSED = "/nonexistent/host_guard/com.apple.LaunchServices.plist"
# Where light 2 reads coding agent sessions under the guard: nowhere, so no repo of a test's is
# live work because the developer happens to have an agent open in a directory of the same path.
HOST_AGENT_SESSIONS_REFUSED = "/nonexistent/host_guard/.claude/projects"
# Where `cli_removal` asks which package installed a tool. Nowhere, so every CLI item's remove
# command is unknown unless a test points it at a fixture runner, as test_cli_removal does.
HOST_PKGUTIL_REFUSED = "/nonexistent/host_guard/pkgutil"
# The home and launchd folders an app's removal reads under the guard: nowhere.
HOST_HOME_REFUSED = "/nonexistent/host_guard/home"
# The system extension database under the guard: nowhere, so no extension is installed.
HOST_SYSTEM_EXTENSIONS_REFUSED = "/nonexistent/host_guard/SystemExtensions/db.plist"
# Where the bundled and the built inventory helper are looked for, relative to `daemon/`.
HOST_INVENTORY_HELPER_REFUSED = "/nonexistent/host_guard/downtimer-inventory"
# Where the build and tool caches are looked for under the guard: nowhere. The home directory
# `~/.bazelrc` and `~/.cache/pre-commit` are read under, Bazel's default output root's parent and
# its system rc file, and the environment `PRE_COMMIT_HOME` and `USER` are read from.
HOST_CACHE_HOME_REFUSED = "/nonexistent/host_guard/home"
HOST_BAZEL_PARENT_REFUSED = "/nonexistent/host_guard/var/tmp"
# The operator's log directory, from the account database rather than HOME, which a test may
# point anywhere. Lowercased because the volume is case-insensitive and a path is compared as text.
PROTECTED_LOG_DIRECTORY = os.path.join(
    pwd.getpwuid(os.getuid()).pw_dir, dtcommon.LOG_DIRECTORY.replace("~/", "", 1)
).lower()
# The operator's support directory, where every light publishes its artifacts and the window
# reads them. A test whose config falls back to a default path would otherwise overwrite the live
# report, and the next scheduled light would publish the fixture rows into the window.
PROTECTED_SUPPORT_DIRECTORY = os.path.join(
    pwd.getpwuid(os.getuid()).pw_dir, dtconfig.SUPPORT_DIR.replace("~/", "", 1)
).lower()
# Every flag that makes an `open` a write; `O_RDONLY` is 0, so a read sets none of them.
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


def install() -> None:
    """Refuse every spawn SPAWNABLE does not name, and every CFPreferences read. Idempotent."""
    # In-process host reads, which spawn nothing: under pyobjc, `dtcommon.read_user_domain` and
    # `effective_preferences` ask CFPreferences directly, so a read a fixture should have
    # answered would pass the spawn guard unseen; without pyobjc the same read is a
    # `defaults export`, which the spawn guard refuses.
    for name in ("CFPreferencesCopyValue", "CFPreferencesCopyAppValue"):
        if hasattr(dtcommon, name) and not getattr(getattr(dtcommon, name), "host_guarded", False):
            setattr(dtcommon, name, refusing_preference_read(name))
    # A filesystem read no spawn guard sees: light 3 lists the operator's ~/Library/Caches for
    # Squirrel's staged updates. Pointed at a folder that cannot exist, so a test running the
    # light finds none unless it calls `staged_updates.survey` with a fixture of its own.
    staged_updates.USER_CACHES = HOST_CACHES_REFUSED
    # The same for Launch Services' per-user preferences, which rosetta reads for the Rosetta
    # choice; a test of it passes a fixture path to `rosetta.survey` or `rosetta.refreshed`.
    rosetta.LAUNCH_SERVICES_PREFERENCES = HOST_LAUNCH_SERVICES_REFUSED
    # The same for the transcripts light 2 reads a session's launch directory and time from; a
    # test of them passes a fixture directory to `agent_sessions.launch_dirs` or the constant.
    agent_sessions.CLAUDE_PROJECTS_DIR = HOST_AGENT_SESSIONS_REFUSED
    # The same for the receipt questions a CLI item's remove command needs, which every report
    # build asks of each tool path; refused here they answer unknown and spawn nothing.
    cli_removal.PKGUTIL = HOST_PKGUTIL_REFUSED
    # The same for an app's removal, which reads the account's Library and the launchd folders
    # for what to remove and what is kept: a test passes a fixture home and launchd directories.
    app_removal.HOME = HOST_HOME_REFUSED
    app_removal.LAUNCHD_DIRECTORIES = (HOST_HOME_REFUSED + "/LaunchAgents",)
    # The same for a removed app's leftovers, which also look for helper apps under both
    # Application Support folders; the account's Library and launchd folders are refused above.
    app_leftovers.EXTRA_BUNDLE_ROOTS = (HOST_HOME_REFUSED + "/Application Support",)
    # The same for the system extensions an app's removal names and a leftover lists, read from
    # db.plist: a test passes its own fixture database by pointing this at it.
    system_extensions.DB_PATH = HOST_SYSTEM_EXTENSIONS_REFUSED
    # Every survey and every app's removal, whatever home and roots a test gave it, lists
    # nothing below an Application Support root, Containers or Group Containers but a helper
    # app's own bundle: a listing there raised macOS 26's app-data prompt on the operator's Mac
    # (`refuse_app_data_listing`). `compose` is the removal's entry, `attach` calls it.
    if not getattr(app_leftovers.survey, "host_guarded", False):
        app_leftovers.survey = app_data_guarded(app_leftovers.survey)
    if not getattr(app_removal.compose, "host_guarded", False):
        app_removal.compose = app_data_guarded(app_removal.compose)
    # The same for the inventory helper: a checkout where `build.sh` has run has one at
    # app/.build/release, and light 3 asks it for the connection type and munki's catalog, so
    # the suite would spawn it there and not in a fresh worktree. Found nowhere, every test
    # reads the same unknown; one that wants a helper passes `tool_paths.inventory_helper` or
    # patches `munki_managed.resolve_inventory_helper`.
    # The same for the build and tool caches light 3 surveys and the git light reads a checkout's
    # Bazel output base from: none is found, and a test of them passes fixture locations or
    # patches these. Go, pip and npm are asked only when found on the light's search path, which
    # a test fills with fixture directories, and any real one the spawn guard below refuses.
    cache_locations.HOME = HOST_CACHE_HOME_REFUSED
    cache_locations.BAZEL_DEFAULT_PARENT = HOST_BAZEL_PARENT_REFUSED
    cache_locations.BAZEL_RC_FILES = (HOST_CACHE_HOME_REFUSED + "/bazel.bazelrc",)
    cache_locations.ENVIRONMENT = {"USER": "host_guard"}
    munki_managed.INVENTORY_BUNDLE_SUBPATH = HOST_INVENTORY_HELPER_REFUSED
    munki_managed.INVENTORY_BUILD_SUBPATH = HOST_INVENTORY_HELPER_REFUSED
    original = subprocess.Popen.__init__
    if getattr(original, "host_guarded", False):
        return

    def guarded(
        self: "subprocess.Popen[Any]", args: Any, *positional: Any, **keywords: Any
    ) -> None:
        argv = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
        program = os.fsdecode(argv[0]) if argv else ""
        if program not in SPAWNABLE:
            refuse("spawn: " + " ".join(os.fsdecode(part) for part in argv[:6]))
        original(self, args, *positional, **keywords)

    # A marker on the function object, which neither checker models.
    guarded.host_guarded = True  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    subprocess.Popen.__init__ = guarded  # type: ignore[method-assign]


def app_data_roots() -> List[str]:
    """The survey's helper-app roots and `app_removal.APP_DATA_ROOTS`, as the modules have them."""
    home = app_removal.home()
    roots = [template.format(home=home) for template in app_leftovers.EXTRA_BUNDLE_ROOTS]
    return roots + app_removal.app_data_roots()


@contextlib.contextmanager
def app_data_listings_refused(roots: Sequence[str]) -> Generator[None, None, None]:
    """While open, a listing below any of `roots` outside an `.app` bundle is refused. Nests:
    the roots open outside are kept, and restored on the way out."""
    before = list(APP_DATA_ROOTS)
    APP_DATA_ROOTS.extend(os.path.abspath(root).rstrip("/").lower() for root in roots)
    try:
        yield
    finally:
        APP_DATA_ROOTS[:] = before


def app_data_guarded(reader: Guarded) -> Guarded:
    """`app_leftovers.survey` or `app_removal.compose`, run with `app_data_listings_refused`
    over the roots as they are at the call."""

    def guarded_survey(*arguments: Any, **keywords: Any) -> Any:
        with app_data_listings_refused(app_data_roots()):
            return reader(*arguments, **keywords)

    guarded_survey.host_guarded = True  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    return typing.cast(Guarded, guarded_survey)


def refuse_app_data_listing(event: str, arguments: Tuple[Any, ...]) -> None:
    """The audit hook for `os.listdir` and `os.scandir`, which `os.walk` and `glob` call too.

    The root itself may list, and so may a helper app's bundle; anything else below it is another
    app's data folder, which macOS 26 guards, as it did Chrome's `Google/Chrome`.
    """
    if event not in ("os.listdir", "os.scandir") or not APP_DATA_ROOTS:
        return
    path = arguments[0]
    if path is None or isinstance(path, int):
        return
    absolute = os.path.abspath(os.fsdecode(path)).rstrip("/")
    for root in APP_DATA_ROOTS:
        if not absolute.lower().startswith(root + os.sep):
            continue
        relative = absolute[len(root) + 1 :].split(os.sep)
        if not any(part.endswith(".app") for part in relative):
            refuse("app data listing: {} {}".format(event, absolute))


def install_log_guard() -> None:
    """Refuse writes under PROTECTED_LOG_DIRECTORY or PROTECTED_SUPPORT_DIRECTORY, for good.

    An audit hook rather than a patch on `dtcommon.open_log_file`, so a second writer - a new
    helper, `os.open`, a rotation's `os.replace` - is refused without anybody listing it here.
    Audit hooks cannot be removed, which is the point: no test can take it back out.
    """
    sys.addaudithook(refuse_log_write)
    sys.addaudithook(refuse_app_data_listing)


def refuse_log_write(event: str, arguments: Tuple[Any, ...]) -> None:
    """The audit hook: `open` is (path, mode, flags); `os.mkdir` and `os.rename` lead with paths."""
    if event == "open":
        if isinstance(arguments[0], int) or not int(arguments[2]) & WRITE_FLAGS:
            return  # an fd being wrapped, or a read
        paths = arguments[:1]
    elif event in ("os.mkdir", "os.rename"):
        paths = arguments[:2] if event == "os.rename" else arguments[:1]
    else:
        return
    for path in paths:
        if under_protected_log_directory(path):
            refuse("log write: {} {}".format(event, os.fsdecode(path)))
        if under_directory(path, PROTECTED_SUPPORT_DIRECTORY):
            refuse("support write: {} {}".format(event, os.fsdecode(path)))


def under_protected_log_directory(path: Any) -> bool:
    return under_directory(path, PROTECTED_LOG_DIRECTORY)


def under_directory(path: Any, directory: str) -> bool:
    if isinstance(path, int):
        return False
    absolute = os.path.abspath(os.fsdecode(path)).lower()
    return absolute == directory or absolute.startswith(directory + os.sep)


def refusing_preference_read(name: str) -> Callable[..., Any]:
    def refused(key: str, domain: str, *scope: Any) -> Any:
        del scope
        refuse("preference read: {} {} {}".format(name, domain, key))

    refused.host_guarded = True  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    return refused


def refuse(what: str) -> None:
    REFUSED.append(what)
    raise HostRefused("{} - answer it with a fixture (tests/host_guard.py)".format(what))


def preference_reader(
    answers: Dict[str, Dict[str, Any]],
) -> Callable[[str, Sequence[str]], Dict[str, Any]]:
    """`dtcommon.read_user_domain`, answering each domain in `answers` and refusing any other.

    A fake that hands every domain the same dictionary cannot tell autopkg's preferences from
    downtimer's own, so a read of the wrong domain passes for a read of the right one. Only the
    keys asked for are answered, as the real reader does, so a caller that reads a key it never
    asked for finds it missing here rather than on somebody's Mac. `answers` is read at call
    time, so a test may change a domain's values after building the reader.
    """

    def read_domain(domain: str, keys: Sequence[str]) -> Dict[str, Any]:
        if domain not in answers:
            refuse("preference domain: " + domain)
        # A dict comprehension over the keys asked for, copied so a caller cannot edit the fixture.
        return {key: copy.deepcopy(answers[domain][key]) for key in keys if key in answers[domain]}

    return read_domain


# Once per process: `python -m host_guard` loads this file twice, as `__main__` (`__mp_main__` in
# a spawned worker) and as the importable `host_guard`, and only that copy's REFUSED is reported.
if __name__ not in ("__main__", "__mp_main__"):
    install_log_guard()

if __name__ == "__main__":
    # Through the importable module, not `__main__`: tests import `host_guard` for its fakes, and
    # one copy of REFUSED is what lets a refusal raised in a fake fail the run here.
    import host_guard

    sys.exit(host_guard.main(sys.argv))
