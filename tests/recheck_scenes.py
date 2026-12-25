"""Scratch machines for the re-check guarantee, one category's finding at a time.

A `Scene` is a temp support directory plus everything around it the daemon would otherwise read
off the Mac running the suite: autopkg's preference domain, dependency verdicts, remote tips,
binary versions and the loaded config are all answered from the scene, per question asked. Git
repositories are real, built under the scene with no global or system git config.

A `Scenario` is one category's finding, the remedy that row hands over, and the ways its
re-check can be left unable to look. `SCENARIOS` has one per re-checkable category, and
`test_recheck_guarantee` fails naming any category that has none.
"""

import contextlib
import copy
import io
import json
import os
import plistlib
import shutil
import struct
import subprocess
import time
import unittest.mock
import urllib.parse
from typing import Any, Callable, Dict, Generator, List, Optional, Sequence, Set, Tuple

import agent_sessions
import app_leftovers
import app_removal
import app_usage
import artifacts
import binary_version
import build_caches
import cache_locations
import categories
import checks_apple
import checks_git
import cli_removal
import cli_tools
import dependencies
import dtcommon
import dtconfig
import host_guard
import jetbrains_toolbox
import operator_cache
import pin_reports
import pkg_receipts
import recipe_feeds
import resolution_model
import resolutions
import resolvers_git
import rosetta
import self_updaters
import staged_updates
import team_managed
from fixture_templates import copy_template, templated
from git_binary import GIT

# Fixture repositories are built and inspected with no global or system git config, so the
# developer's identity, signing, hooks and templates never reach them.
GIT_ENVIRONMENT = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
}
AUTOPKG_DOMAIN = "com.github.autopkg"
# The real one, captured before any scene patches it.
REAL_RUN = dtcommon.run
# A reason no row can close: what `nothing verified` and a feed that would not answer look like.
UNCLOSABLE = "fixture_unclosable"


def failure(reason: str, category: str = "", count: int = 1) -> Dict[str, Any]:
    """One structured light reason, as a light publishes it."""
    return dict(dtcommon.failure(reason, "{} (fixture)".format(reason), category, count))


class Scene:
    """A scratch support directory and the machine it describes, patched in while `isolated`.

    `templates`, when given, is a directory the caller owns for the length of a test class:
    each repository is built there once and every scene gets its own copy. Without it, every
    repository is built in place.
    """

    def __init__(self, root: str, templates: str = "") -> None:
        self.root = root
        self.templates = templates
        self.support = os.path.join(root, "support")
        self.status_path = os.path.join(self.support, "status.json")
        self.report_path = os.path.join(self.support, resolutions.RESOLUTIONS_FILENAME)
        self.applications = os.path.join(root, "Applications")
        self.overrides = os.path.join(root, "RecipeOverrides")
        self.recipe_repos = os.path.join(root, "RecipeRepos")
        self.binaries = os.path.join(root, "bin")
        # The receipts the bill-of-materials sweep reads, so it never reads the host's.
        self.receipts = os.path.join(root, "receipts")
        for directory in (
            self.support,
            self.applications,
            self.overrides,
            self.recipe_repos,
            self.binaries,
            self.receipts,
        ):
            os.makedirs(directory)
        self.config: Dict[str, Any] = {
            "status_path": self.status_path,
            # Absent on purpose, so no dependency row offers an `autopkg run` built from a real
            # inventory lookup.
            "tool_paths": {
                "autopkg": os.path.join(root, "no-autopkg-here"),
                # The binary the scene builds with, so the daemon's git calls are the ones
                # `run` admits and nothing reaches git through the xcrun shim.
                "git": GIT,
            },
            "autopkg": {
                "recipe_map_path": os.path.join(self.support, "autopkg-recipe-map.json"),
                "override_dirs": [self.overrides],
                "app_dirs": [self.applications],
            },
            # Grace 0: a repo committed to a second ago is not "being worked on", so its
            # findings are faults and its row blocks, as an untouched repo's would. The light is
            # on: a scene describes a Mac whose repositories are checked, and off, every Git row
            # leaves the report.
            "git": {"enabled": True, "dirty_grace_days": 0},
        }
        # CACHE_DIR too: the autopkg-updates row reads the operator's own cache for a package
        # its last run built, and with the key unset that is ~/Library/AutoPkg/Cache on the host.
        self.operator_cache = os.path.join(root, "operator-autopkg-cache")
        self.autopkg_preferences: Dict[str, Any] = {
            "RECIPE_OVERRIDE_DIRS": [self.overrides],
            "CACHE_DIR": self.operator_cache,
        }
        self.dependency_verdicts: Dict[str, Tuple[bool, str]] = {}
        self.binary_versions: Dict[str, str] = {}
        # `pkgutil --files <id>` per package id; unscripted is a package with no files on disk.
        self.package_files: Dict[str, str] = {}
        self.remote_tips: Dict[str, str] = {}
        # Light 3's usage sources: when each app path was last opened, which bundles are running
        # now, and why the sources could not be read, when they could not.
        self.last_opened: Dict[str, int] = {}
        self.running_bundles: Set[str] = set()
        self.usage_unreadable = ""
        self.lights: Dict[str, Dict[str, Any]] = {
            key: {
                "key": key,
                "label": key,
                "passed": True,
                "summary": "fine",
                "details": [],
                "failures": [],
            }
            for key in categories.LIGHT_KEYS
        }

    # -- the machine, answered per question -------------------------------------------------

    def read_domain(self, domain: str, keys: Sequence[str]) -> Dict[str, Any]:
        """autopkg's domain from the scene, the keys asked for only; any other domain refused."""
        return host_guard.preference_reader({AUTOPKG_DOMAIN: self.autopkg_preferences})(
            domain, keys
        )

    def verify_dependency(self, name: str, config: Dict[str, Any]) -> Tuple[bool, str]:
        del config
        return self.dependency_verdicts.get(name, (True, "{}: fine (fixture)".format(name)))

    def measure_dependency(
        self, name: str, config: Dict[str, Any], path: str = ""
    ) -> dependencies.Verdict:
        """`verify_dependency`'s answer, with no version: nothing was executed."""
        del path
        ok, detail = self.verify_dependency(name, config)
        return ok, detail, ""

    def query_remote_tip(
        self,
        repo_path: str,
        git_path: str,
        remote: str = "origin",
        ref: str = "HEAD",
        overrides: Sequence[str] = (),
    ) -> Tuple[str, str, str]:
        """The network question, per repo: (sha, reason, detail). Unscripted is unreachable."""
        del git_path, remote, ref, overrides
        sha = self.remote_tips.get(repo_path, "")
        if sha:
            return sha, "", ""
        return "", checks_git.SKIP_ASK_FAILED, "unreachable (fixture)"

    def read_version(self, path: str, receipt_reader: Any = None) -> Tuple[str, str, str]:
        del receipt_reader
        return self.binary_versions.get(path, ""), "fixture", ""

    def load_config(self, config_path: str) -> Tuple[Dict[str, Any], None]:
        del config_path
        return copy.deepcopy(self.config), None

    def load_usage(self, config: Dict[str, Any], *arguments: Any) -> app_usage.UsageIndex:
        """Light 3's usage index from the scene, answered per app by the real `classify`."""
        del config, arguments
        return {
            "available": not self.usage_unreadable,
            "reason": self.usage_unreadable,
            "db_path": "",
            "threshold_days": app_usage.DEFAULT_UNUSED_AFTER_DAYS,
            "coverage_days": 365,
            "unmonitored_unused": False,
            "approaching_days": 14,
            "now_epoch": int(time.time()),
            "record_count": len(self.last_opened),
            "spotlight_count": 0,
            "last_used": dict(self.last_opened),
            "live_roots": set(self.running_bundles),
            "developer_bundle": "",
        }

    def spotlight_last_used(self, app_path: str) -> Optional[int]:
        """Spotlight has no date for anything here, so munki's record and liveness decide."""
        del app_path
        return None

    def open_app(self, path: str) -> None:
        """What opening an app leaves behind: a launch record dated now."""
        self.last_opened[path] = int(time.time())

    def run(self, argv: Any, *arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
        """`dtcommon.run`, for git against the scene's own repositories and pkgutil's file lists
        and file owners.

        Anything else reaching a subprocess here is the daemon asking the host something the
        scene was supposed to answer - `defaults`, `codesign` - so it fails the test loudly.
        """
        if list(argv)[:2] == [pkg_receipts.PKGUTIL, "--files"]:
            return 0, self.package_files.get(str(list(argv)[-1]), ""), ""
        if list(argv)[1:2] == ["--file-info"]:
            # A file no package installed, as `pkgutil --file-info` words it: asked wherever
            # `cli_removal.PKGUTIL` exists, which host_guard points nowhere and a Mac does not.
            return 0, "volume: /\npath: {}\n".format(list(argv)[-1]), ""
        if list(argv)[:1] != [GIT]:
            raise AssertionError("unscripted subprocess: " + " ".join(str(part) for part in argv))
        return REAL_RUN(argv, *arguments, **keywords)

    @contextlib.contextmanager  # a context manager so every patch unwinds with the test
    def isolated(self) -> Generator["Scene", None, None]:
        """Every read the daemon would make of the host, answered by this scene instead."""
        with contextlib.ExitStack() as stack:
            for target, attribute, replacement in (
                (dtcommon, "read_user_domain", self.read_domain),
                (dependencies, "verify_dependency", self.verify_dependency),
                (dependencies, "measure_dependency", self.measure_dependency),
                (checks_git, "query_remote_tip", self.query_remote_tip),
                # The scene's remotes are paths on disk, which the light's protocol allowlist
                # refuses; widened the way the upstream tests widen it, so they can be asked.
                (checks_git, "ALLOWED_PROTOCOLS", ("https", "ssh", "file")),
                (cli_tools, "read_version", self.read_version),
                (cli_tools, "buildinfo_only", self.read_version),
                (binary_version, "RECEIPTS_DIRECTORY", self.receipts),
                (dtconfig, "load_config", self.load_config),
                (dtcommon, "run", self.run),
                (resolvers_git, "PRECOMMIT_CACHE_DB", os.path.join(self.root, "no-cache.db")),
                # Not the host's build caches, Bazel rc files or pre-commit store.
                (cache_locations, "HOME", os.path.join(self.root, "no-home")),
                (cache_locations, "BAZEL_DEFAULT_PARENT", os.path.join(self.root, "no-var-tmp")),
                (cache_locations, "BAZEL_RC_FILES", ()),
                (cache_locations, "ENVIRONMENT", {"USER": "scene"}),
                # Fixtures are megabytes, so the 100 MB line floor is scaled to 1 MB with them.
                (operator_cache, "LISTED_FLOOR_BYTES", 10**6),
                # Not the developer's agent sessions, even under plain unittest.
                (agent_sessions, "CLAUDE_PROJECTS_DIR", os.path.join(self.root, "no-sessions")),
                (app_usage, "load_usage", self.load_usage),
                (app_usage, "spotlight_last_used", self.spotlight_last_used),
                # Not the host's Homebrew, Brewfiles, carafe, Workbrew or Jamf: a scene has none.
                (team_managed, "HOMEBREW_PREFIXES", (os.path.join(self.root, "no-homebrew"),)),
                (team_managed, "HOME", os.path.join(self.root, "no-home")),
                (team_managed, "HOMEBREW_VARIABLES", ()),
                (team_managed, "JAMF_BINARIES", ()),
                (cli_removal, "CARAFE", os.path.join(self.root, "no-carafe")),
                (cli_removal, "WORKBREW_BREW", os.path.join(self.root, "no-workbrew")),
                # Not the host's Software Update preferences: a scene's scan has no plist.
                (
                    checks_apple,
                    "SOFTWAREUPDATE_PREFERENCES",
                    os.path.join(self.root, "no-softwareupdate.plist"),
                ),
            ):
                stack.enter_context(unittest.mock.patch.object(target, attribute, replacement))
            stack.enter_context(unittest.mock.patch.dict(os.environ, GIT_ENVIRONMENT))
            yield self

    # -- what the lights published ----------------------------------------------------------

    def fail(self, light_key: str, *reasons: Dict[str, Any]) -> None:
        light = self.lights[light_key]
        light["failures"].extend(copy.deepcopy(list(reasons)))
        light["passed"] = False
        light["summary"] = "; ".join(str(reason["text"]) for reason in light["failures"])

    def publish_light_view(self) -> None:
        """status.json as the lights left it, then the report rebuilt the way a light does.

        autopkg's own cache is walked first, as light 3 walks it, because a report build reads
        that walk rather than taking one."""
        resolutions.publish_operator_cache_survey(self.config, self.status_path)
        lights = [self.lights[key] for key in categories.LIGHT_KEYS]
        error = artifacts.publish(
            self.status_path,
            resolutions.STATUS_SCHEMA,
            {
                "all_pass": all(light["passed"] for light in lights),
                "lights": lights,
            },
        )
        assert not error, error
        error = resolutions.publish(self.status_path, self.config) or ""
        assert not error, error

    # -- running the button -----------------------------------------------------------------

    def recheck(
        self, category: str, path: str = "", json_line: bool = True
    ) -> Tuple[int, Dict[str, Any], str]:
        """`resolutions.py --recheck`, through `main`. (exit code, outcome document, stdout)."""
        argv = [
            "--recheck",
            category,
            "--status",
            self.status_path,
            "--config",
            os.path.join(self.root, "config.json"),
        ]
        if path:
            argv += ["--path", path]
        if json_line:
            argv.append("--outcome-json")
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = resolutions.main(argv)
        output = captured.getvalue()
        lines = [line for line in output.splitlines() if line.strip()]
        document = json.loads(lines[-1]) if json_line else {}
        return code, document, output

    # -- reading what is on disk ------------------------------------------------------------

    def rows(self, category: str) -> List[Dict[str, Any]]:
        payload, error = artifacts.load(self.report_path, resolutions.RESOLUTIONS_SCHEMA)
        assert not error, error
        return [row for row in payload["resolutions"] if row.get("category") == category]

    def blocking_categories(self) -> List[str]:
        payload, _ = artifacts.load(self.report_path, resolutions.RESOLUTIONS_SCHEMA)
        return sorted(
            {
                str(row.get("category"))
                for row in payload.get("resolutions", [])
                if row.get("blocks_light")
            }
        )

    def light(self, key: str) -> Dict[str, Any]:
        status, error = artifacts.load(self.status_path, resolutions.STATUS_SCHEMA)
        assert not error, error
        return next(light for light in status["lights"] if light["key"] == key)

    def reasons_naming(self, category: str) -> List[Tuple[str, Dict[str, Any]]]:
        """(light key, reason) for every reason a failing light has that names `category`."""
        status, _ = artifacts.load(self.status_path, resolutions.STATUS_SCHEMA)
        return [
            (light["key"], reason)
            for light in status.get("lights", [])
            if not light.get("passed")
            for reason in light.get("failures", [])
            if category in str(reason.get("category", "")).split(",")
        ]

    def snapshot(self) -> Dict[str, Tuple[bytes, int, int]]:
        """Bytes, inode and mtime of both published documents."""
        taken: Dict[str, Tuple[bytes, int, int]] = {}
        for path in (self.status_path, self.report_path):
            with open(path, "rb") as handle:
                contents = handle.read()
            state = os.stat(path)
            taken[os.path.basename(path)] = (contents, state.st_ino, state.st_mtime_ns)
        return taken

    # -- building artifacts and the disk they describe --------------------------------------

    def write_artifact(self, filename: str, schema: int, payload: Dict[str, Any]) -> str:
        path = os.path.join(self.support, filename)
        error = artifacts.publish(path, schema, payload)
        assert not error, error
        return path

    def bundle(self, name: str, bundle_id: str, version: str) -> str:
        """An app bundle with the two keys the store re-check reads."""
        contents = os.path.join(self.applications, name + ".app", "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump(
                {"CFBundleIdentifier": bundle_id, "CFBundleShortVersionString": version}, handle
            )
        return os.path.dirname(contents)

    def recipe_map(self, entries: List[Dict[str, Any]]) -> None:
        self.write_artifact(
            "autopkg-recipe-map.json", resolutions.RECIPE_MAP_SCHEMA, {"entries": entries}
        )

    def add_recipe_repo(self, name: str) -> str:
        """What `autopkg repo-add <name>` leaves behind: a checkout and both preference lists."""
        checkout = os.path.join(self.recipe_repos, resolution_model.RECIPE_REPO_PREFIX + name)
        os.makedirs(checkout, exist_ok=True)
        self.autopkg_preferences.setdefault("RECIPE_REPOS", {})[checkout] = {
            "URL": "https://github.com/autopkg/{}".format(name)
        }
        self.autopkg_preferences.setdefault("RECIPE_SEARCH_DIRS", []).append(checkout)
        return checkout

    def make_override(self, recipe: str) -> str:
        """What `autopkg make-override <recipe>` writes."""
        path = os.path.join(self.overrides, recipe + ".recipe")
        with open(path, "wb") as handle:
            plistlib.dump({"Identifier": "local.{}".format(recipe)}, handle)
        return path

    def git(self, cwd: str, *arguments: str) -> str:
        completed = subprocess.run(
            [
                GIT,
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "-c",
                "commit.gpgsign=false",
                *arguments,
            ],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
            env=dict(os.environ, **GIT_ENVIRONMENT),
        )
        return completed.stdout

    def repository(self, name: str, parent: str = "", branch: str = "topic") -> str:
        """A clone of its own bare origin, checked out on `branch` with that branch pushed.

        From the templates, a copy of the one built for this name and branch, with the copy's
        one absolute path, `origin`'s URL, pointed at its own origin before anything reads it.
        """
        origin = os.path.join(self.root, "origins", name + ".git")
        path = os.path.join(parent or os.path.join(self.root, "GitHub"), name)
        if not self.templates:
            self.build_repository(origin, path, branch)
            return path
        template = templated(
            os.path.join(self.templates, "{}@{}".format(name, branch)),
            # A lambda: the build, deferred until the first scene in the class asks for it.
            lambda directory: self.build_repository(
                os.path.join(directory, "origin.git"),
                os.path.join(directory, "work", name),
                branch,
            ),
        )
        copy_template(os.path.join(template, "origin.git"), origin)
        copy_template(os.path.join(template, "work", name), path)
        self.git(path, "remote", "set-url", "origin", origin)
        return path

    def build_repository(self, origin: str, path: str, branch: str) -> None:
        """`repository`, built in place at `origin` and `path`."""
        name = os.path.basename(path)
        os.makedirs(origin)
        self.git(origin, "init", "--quiet", "--bare", "--initial-branch=main")
        parent = os.path.dirname(path)
        os.makedirs(parent, exist_ok=True)
        self.git(parent, "init", "--quiet", "--initial-branch=main", name)
        with open(os.path.join(path, "README"), "w") as handle:
            handle.write(name + "\n")
        self.git(path, "add", "README")
        self.git(path, "commit", "--quiet", "-m", "seed")
        self.git(path, "remote", "add", "origin", origin)
        self.git(path, "push", "--quiet", "-u", "origin", "main")
        self.git(path, "remote", "set-head", "origin", "main")
        if branch != "main":
            self.git(path, "checkout", "--quiet", "-b", branch)
            with open(os.path.join(path, "WORK"), "w") as handle:
                handle.write("work\n")
            self.git(path, "add", "WORK")
            self.git(path, "commit", "--quiet", "-m", "work")
            self.git(path, "push", "--quiet", "-u", "origin", branch)

    def inspect_into_records(self, paths: List[str], tips: Dict[str, str]) -> None:
        """git-repos.json as the light writes it, from a real inspection of each repo."""
        records = []
        for path in paths:
            tip = tips.get(path, "")
            # The light hands inspect_repo an answer, not a bare sha: what was asked, and either
            # the tip that came back or the reason none did.
            answer = checks_git.unasked(
                "" if tip else checks_git.SKIP_ASK_FAILED, "", "origin", "HEAD"
            )
            answer["sha"] = tip
            answer["asked_epoch"] = int(time.time()) if tip else 0
            _, _, record = checks_git.inspect_repo(
                path,
                False,
                GIT,
                checks_git.recipe_repo_max_age_days(self.config),
                int(self.config["git"]["dirty_grace_days"]),
                False,
                answer,
            )
            records.append(record)
        self.write_artifact(
            resolvers_git.GIT_RECORDS_FILENAME, checks_git.GIT_RECORDS_SCHEMA, {"repos": records}
        )

    def run_item_command(self, category: str, path: str) -> None:
        """Run the command the row hands over for one item - the operator's half of the loop."""
        commands = [
            str(entry["command"])
            for row in self.rows(category)
            for entry in row["items"]
            if entry["path"] == path
        ]
        assert commands and commands[0], "no command handed over for {}".format(path)
        subprocess.run(
            ["/bin/sh", "-c", commands[0]],
            check=True,
            capture_output=True,
            env=dict(os.environ, **GIT_ENVIRONMENT),
        )

    def pin_report(self, kind: str, stale: int) -> str:
        """A fresh auditor's report with `stale` pins behind, in a repo ticked in Tools."""
        setting, _ = resolutions.PIN_REPORT_SETTINGS[kind]
        path = os.path.join(self.root, kind + "-report.json")
        repo = os.path.join(self.root, "toolchain-repo")
        self.config["git"]["toolchain_repos"] = [repo]
        self.config["git"].setdefault("pin_reports", {})[setting] = path
        status = "stale" if stale else "current"
        body: Dict[str, Any]
        if kind == pin_reports.KIND_TERRAFORM:
            body = {
                "totals": {"pins": 1, "stale": stale, "major_behind": 0, "errors": 0, "locks": 1},
                "locks": [
                    {
                        "path": os.path.join(repo, ".terraform.lock.hcl"),
                        "pins": [
                            {
                                "source": "registry.terraform.io/hashicorp/aws",
                                "version": "5.0.0",
                                "status": status,
                                "latest_in_major": "5.1.0",
                                "latest_stable": "5.1.0",
                            }
                        ],
                    }
                ],
            }
        else:
            body = {
                "totals": {"pins": 1, "stale": stale, "errors": 0, "configs": 1},
                "configs": [
                    {
                        "path": os.path.join(repo, ".pre-commit-config.yaml"),
                        "pins": [
                            {
                                "github_repo": "pre-commit/pre-commit-hooks",
                                "rev": "v4.0.0",
                                "status": status,
                                "latest_tag": "v5.0.0",
                            }
                        ],
                    }
                ],
            }
        body.update({"schema": pin_reports.SUPPORTED_SCHEMA, "generated_utc": dtcommon.utc_stamp()})
        with open(path, "w") as handle:
            json.dump(body, handle)
        return path


def remove(path: str) -> None:
    """Gone, file or directory - the scene lives in a temp directory the test owns."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def rewrite_schema(path: str, schema: int) -> None:
    """The same artifact at a schema this reader does not know."""
    with open(path) as handle:
        payload = json.load(handle)
    payload["schema"] = schema
    with open(path, "w") as handle:
        json.dump(payload, handle)


class Scenario:
    """One category's finding, the remedy its row hands over, and how to blind its re-check.

    `unremedied` is what a re-check of the finding answers before anything was done. It is
    *open* everywhere a re-check can measure that the finding is still there, and *unknown* only
    where it cannot - with `unremedied_because` saying why, so the exception is argued rather
    than assumed.
    """

    category = ""
    unremedied = resolutions.RECHECK_OPEN
    unremedied_because = ""

    def build(self, scene: Scene) -> None:
        raise NotImplementedError

    def remedy(self, scene: Scene) -> None:
        raise NotImplementedError

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        """Ways to leave this category's input unreadable. The refused lock is every category's."""
        return {}

    def items(self, scene: Scene) -> List[str]:
        """Item paths for a per-item re-check; empty where rows have none."""
        del scene
        return []

    def remedy_item(self, scene: Scene, path: str) -> None:
        raise NotImplementedError


def artifact_blindfolds(filename: str, foreign_schema: int) -> Dict[str, Callable[[Scene], None]]:
    """The two ways an artifact a re-check reads stops being readable."""
    return {
        "{} missing".format(filename): lambda scene: remove(os.path.join(scene.support, filename)),
        "{} at schema {}".format(filename, foreign_schema): lambda scene: rewrite_schema(
            os.path.join(scene.support, filename), foreign_schema
        ),
    }


class Dependencies(Scenario):
    category = "dependencies"

    def build(self, scene: Scene) -> None:
        scene.dependency_verdicts["git"] = (False, "git: 2.30.0 is below the 2.40.0 floor")
        # Filed under apple, failing git: the reason lives on the light that needs the tool.
        scene.fail("git", failure("dependency_unusable", "dependencies"))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        scene.dependency_verdicts["git"] = (True, "git: 2.47.0, signature pinned")


class MacAppStore(Scenario):
    category = "mac-app-store"
    APPS = (("Vinegar", "com.example.Vinegar"), ("Keynote", "com.example.Keynote"))

    def build(self, scene: Scene) -> None:
        # The bundle path each record has, as the light writes it: the re-check reads there.
        records = [
            {
                "app": name,
                "bundle_id": bundle_id,
                "version": "1.0",
                "store_version": "1.1",
                "store_adam_id": "1",
                "via": "adam-id",
                "path": scene.bundle(name, bundle_id, "1.0"),
            }
            for name, bundle_id in self.APPS
        ]
        scene.write_artifact(
            resolutions.MAC_APP_STORE_FILENAME,
            checks_apple.STORE_RECORDS_SCHEMA,
            {"apps": records},
        )
        scene.fail("apple", failure("store_apps_outdated", "mac-app-store", 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for name, bundle_id in self.APPS:
            scene.bundle(name, bundle_id, "1.1")  # pressing Update replaces the bundle

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds(resolutions.MAC_APP_STORE_FILENAME, 99)

    def items(self, scene: Scene) -> List[str]:
        return sorted(bundle_id for _, bundle_id in self.APPS)

    def remedy_item(self, scene: Scene, path: str) -> None:
        name = next(name for name, bundle_id in self.APPS if bundle_id == path)
        scene.bundle(name, path, "1.1")


class GitRepos(Scenario):
    """Two repos checked out on a pushed topic branch; the row hands over `git switch`."""

    category = "git-repos"

    def build(self, scene: Scene) -> None:
        scene.inspect_into_records([scene.repository("alpha"), scene.repository("beta")], {})
        scene.fail("git", failure("repos_need_attention", "git-repos", 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            scene.run_item_command(self.category, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds(resolvers_git.GIT_RECORDS_FILENAME, 99)

    def items(self, scene: Scene) -> List[str]:
        return [os.path.join(scene.root, "GitHub", name) for name in ("alpha", "beta")]

    def remedy_item(self, scene: Scene, path: str) -> None:
        scene.run_item_command(self.category, path)


class DuplicateRecipeRepos(Scenario):
    category = "duplicate-recipe-repos"

    def checkout(self, scene: Scene) -> str:
        return os.path.join(scene.root, "GitHub", "fixture-recipes")

    def build(self, scene: Scene) -> None:
        os.makedirs(self.checkout(scene))
        scene.autopkg_preferences["RECIPE_REPOS"] = {
            os.path.join(scene.recipe_repos, "com.github.autopkg.fixture-recipes"): {}
        }
        scene.write_artifact(
            resolvers_git.GIT_RECORDS_FILENAME,
            checks_git.GIT_RECORDS_SCHEMA,
            {
                "repos": [
                    {
                        "name": "fixture-recipes",
                        "path": self.checkout(scene),
                        "is_recipe_repo": False,
                        "dirty_count": 0,
                        "ahead": 0,
                        "problems": [],
                        "local_work": "none",
                        "remediation_class": checks_git.CLASS_CLEAN,
                    }
                ],
            },
        )
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        remove(self.checkout(scene))  # the second copy, removed by hand as the row says

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds(resolvers_git.GIT_RECORDS_FILENAME, 99)


class ReferenceClones(Scenario):
    category = "reference-clones"

    def clone(self, scene: Scene) -> str:
        return os.path.join(scene.root, "GitHub", "osquery")

    def build(self, scene: Scene) -> None:
        path = self.clone(scene)
        os.makedirs(os.path.join(path, ".git", "objects", "pack"))
        os.makedirs(os.path.join(path, ".git", "modules", "libraries"))
        with open(os.path.join(path, ".git", "objects", "pack", "pack-1.pack"), "wb") as handle:
            handle.write(b"\0" * 4096)
        with open(os.path.join(path, ".gitmodules"), "w") as handle:
            handle.write("[submodule]\n")
        scene.write_artifact(
            resolvers_git.GIT_RECORDS_FILENAME,
            checks_git.GIT_RECORDS_SCHEMA,
            {
                "repos": [
                    {
                        "name": "osquery",
                        "path": path,
                        "reference_clone": True,
                        "problems": [],
                        "remote_url": "https://example.invalid/osquery.git",
                        "own_commit_age_days": -1,
                        "remediation_class": checks_git.CLASS_CLEAN,
                    }
                ],
            },
        )
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        # The shallow clone swapped in has no submodule history, which is the whole row.
        remove(os.path.join(self.clone(scene), ".git", "modules"))

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds(resolvers_git.GIT_RECORDS_FILENAME, 99)


class PinCategory(Scenario):
    """A pin audit category: a fresh report's stale pin is a row that fails no light."""

    def other(self) -> str:
        return (
            pin_reports.KIND_PRECOMMIT
            if self.category == pin_reports.KIND_TERRAFORM
            else pin_reports.KIND_TERRAFORM
        )

    def build(self, scene: Scene) -> None:
        scene.pin_report(self.category, stale=1)
        scene.pin_report(self.other(), stale=0)
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        # The pin edited to the newer rev and the audit re-run: the report says so.
        scene.pin_report(self.category, stale=0)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def report_missing(scene: Scene) -> None:
            setting, _ = resolutions.PIN_REPORT_SETTINGS[self.category]
            remove(scene.config["git"]["pin_reports"][setting])

        def none_ticked(scene: Scene) -> None:
            scene.config["git"]["toolchain_repos"] = []

        return {"audit report missing": report_missing, "no repo ticked in Tools": none_ticked}


class Terraform(PinCategory):
    category = pin_reports.KIND_TERRAFORM


class PreCommit(PinCategory):
    category = pin_reports.KIND_PRECOMMIT


def map_entry(scene: Scene, app: str, **fields: Any) -> Dict[str, Any]:
    """One recipe-map entry for an app installed in the scene."""
    entry: Dict[str, Any] = {
        "app": app,
        "path": os.path.join(scene.applications, app + ".app"),
        "bundle_id": "",
        "state": "no_recipe",
        "recipe": "",
        "repo": "",
        "usage": "in-use",
        "approved": True,
        "override_path": "",
        "download_repo": "",
        "available_types": [],
        "days_idle": None,
    }
    entry.update(fields)
    os.makedirs(entry["path"], exist_ok=True)
    return entry


class AutopkgRepos(Scenario):
    """An app whose `.install` recipe is in a repo nobody added; the row hands over repo-add."""

    category = "autopkg-repos"

    def build(self, scene: Scene) -> None:
        scene.recipe_map(
            [
                map_entry(
                    scene,
                    "Foo",
                    state="needs_repo",
                    recipe="Foo.install",
                    repo="fixture-recipes",
                )
            ]
        )
        scene.fail("thirdparty", failure("apps_not_ready", "autopkg-overrides,autopkg-repos"))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        scene.add_recipe_repo("fixture-recipes")

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds("autopkg-recipe-map.json", 1)


class AutopkgOverrides(Scenario):
    category = "autopkg-overrides"
    RECIPES = ("Bar.install", "Paw.install")

    def build(self, scene: Scene) -> None:
        scene.recipe_map(
            [
                map_entry(
                    scene,
                    recipe.split(".")[0],
                    state="needs_override",
                    recipe=recipe,
                    repo="fixture-recipes",
                )
                for recipe in self.RECIPES
            ]
        )
        scene.fail("thirdparty", failure("apps_not_ready", "autopkg-overrides,autopkg-repos", 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for recipe in self.RECIPES:
            scene.make_override(recipe)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds("autopkg-recipe-map.json", 1)

    def items(self, scene: Scene) -> List[str]:
        # The item path is the app bundle; its recipe is what the remedy makes an override of.
        return [
            os.path.join(scene.applications, recipe.split(".")[0] + ".app")
            for recipe in self.RECIPES
        ]

    def remedy_item(self, scene: Scene, path: str) -> None:
        scene.make_override(os.path.basename(path)[: -len(".app")] + ".install")


class AutopkgRecipes(Scenario):
    category = "autopkg-recipes"
    unremedied = resolutions.RECHECK_UNKNOWN
    unremedied_because = (
        "the recipe map is light 3's index from its last run, so a recipe authored upstream "
        "since is invisible offline; only the app having gone is measurable"
    )

    def build(self, scene: Scene) -> None:
        scene.recipe_map(
            [
                map_entry(
                    scene,
                    "Zed",
                    state="no_install_recipe",
                    download_repo="zed-recipes",
                    available_types=["download"],
                )
            ]
        )
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        remove(os.path.join(scene.applications, "Zed.app"))

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds("autopkg-recipe-map.json", 1)


class UnusedApps(Scenario):
    """Two apps idle past the threshold. The remedy driven is opening them, the one the row hands
    over a command for; removal clears from the disk alone and is tested on its own."""

    category = "unused-apps"
    APPS = ("Ancient", "Dusty")
    IDLE_DAYS = 200

    def build(self, scene: Scene) -> None:
        scene.recipe_map(
            [map_entry(scene, app, usage="unused", days_idle=self.IDLE_DAYS) for app in self.APPS]
        )
        for path in self.items(scene):
            scene.last_opened[path] = int(time.time()) - self.IDLE_DAYS * 86400
        scene.fail("thirdparty", failure("apps_unused", "unused-apps", 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            scene.open_app(path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return dict(
            artifact_blindfolds("autopkg-recipe-map.json", 1),
            **{"usage sources unreadable": usage_unreadable},
        )

    def items(self, scene: Scene) -> List[str]:
        return [os.path.join(scene.applications, app + ".app") for app in self.APPS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        scene.open_app(path)


def usage_unreadable(scene: Scene) -> None:
    """What every degraded usage path looks like to a re-check: an index with a reason."""
    scene.usage_unreadable = "munki usage database not present (fixture)"


class CliTools(Scenario):
    """Two tools behind upstream with a recipe that installs where the shell will find it."""

    category = "cli-tools"
    TOOLS = (("gh", "GitHubCLI"), ("rg", "ripgrep"))

    def build(self, scene: Scene) -> None:
        tools = []
        for name, recipe in self.TOOLS:
            path = os.path.join(scene.binaries, name)
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\n")
            scene.binary_versions[path] = "2.0.0"
            tools.append(
                {
                    "name": name,
                    "path": path,
                    "version": "2.0.0",
                    "upstream_version": "2.1.0",
                    "currency": cli_tools.CURRENCY_BEHIND,
                    "installable_types": ["install"],
                    "install_recipe": recipe,
                    "recipe": recipe,
                    "recipe_note": "",
                }
            )
        scene.write_artifact(
            cli_tools.INVENTORY_FILENAME,
            cli_tools.INVENTORY_SCHEMA,
            {
                "tools": tools,
                # The install directory ahead of the tool's own, so the install takes effect.
                "search_path": [resolutions.CLI_INSTALL_DIR_DEFAULT, scene.binaries],
            },
        )
        scene.fail("thirdparty", failure("cli_tools_behind", "cli-tools", 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds(cli_tools.INVENTORY_FILENAME, 1)

    def items(self, scene: Scene) -> List[str]:
        return [os.path.join(scene.binaries, name) for name, _ in self.TOOLS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        # The row's two steps: `autopkg make-override`, then the run that replaced the binary.
        # Leaving the override out would leave the tool on the unmanaged row the light reports.
        recipe = dict(self.TOOLS)[os.path.basename(path)]
        scene.make_override(recipe + ".install")
        scene.binary_versions[path] = "2.1.0"


class CliToolRepos(Scenario):
    category = "cli-tool-repos"

    def build(self, scene: Scene) -> None:
        path = os.path.join(scene.binaries, "ffmpeg")
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n")
        scene.write_artifact(
            cli_tools.INVENTORY_FILENAME,
            cli_tools.INVENTORY_SCHEMA,
            {
                "tools": [
                    {
                        "name": "ffmpeg",
                        "path": path,
                        "version": "7.0",
                        "upstream_version": "",
                        "currency": cli_tools.CURRENCY_UNKNOWN,
                        "recipe_note": "repo not added: fixture-recipes",
                    }
                ],
                "search_path": [scene.binaries],
            },
        )
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        scene.add_recipe_repo("fixture-recipes")

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds(cli_tools.INVENTORY_FILENAME, 1)


class JetBrainsToolbox(Scenario):
    """Two Toolbox IDEs a release behind their channel; Toolbox's update replaces the bundle."""

    category = jetbrains_toolbox.CATEGORY
    TOOLS = (("GoLand", "Goland", "GO"), ("PyCharm", "PyCharm-P", "PCP"))

    def ide(self, scene: Scene, name: str, version: str, build: str) -> str:
        contents = os.path.join(scene.applications, name + ".app", "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump(
                {
                    "CFBundleShortVersionString": version,
                    "CFBundleVersion": "XX-" + build,
                },
                handle,
            )
        return os.path.dirname(contents)

    def build(self, scene: Scene) -> None:
        records = []
        for name, tool_id, code in self.TOOLS:
            records.append(
                {
                    "tool_id": tool_id,
                    "name": name,
                    "path": self.ide(scene, name, "2026.2.2", "262.10315.1"),
                    "feed_code": code,
                    "channel_type": "release",
                    "installed_version": "2026.2.2",
                    "installed_build": "262.10315.1",
                    "version_source": "Info.plist",
                    "latest_version": "2026.2.3",
                    "latest_build": "262.10968.9",
                    "latest_date": "2026-09-18",
                    "currency": jetbrains_toolbox.CURRENCY_BEHIND,
                    "reason": "",
                    "unused": False,
                }
            )
        scene.write_artifact(
            jetbrains_toolbox.RECORDS_NAME,
            jetbrains_toolbox.RECORDS_SCHEMA,
            {
                "toolbox": {
                    "state": jetbrains_toolbox.STATE_READ,
                    "note": "",
                    "app_version": "3.8",
                    "currency_enabled": True,
                },
                "tools": records,
            },
        )
        scene.fail("thirdparty", failure("toolbox_tools_behind", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def unreadable_bundles(scene: Scene) -> None:
            for path in self.items(scene):
                with open(os.path.join(path, "Contents", "Info.plist"), "wb") as handle:
                    handle.write(b"<plist><dict><key>CFBundle")

        def state_was_unreadable(scene: Scene) -> None:
            path = os.path.join(scene.support, jetbrains_toolbox.RECORDS_NAME)
            with open(path) as handle:
                payload = json.load(handle)
            payload["toolbox"]["state"] = jetbrains_toolbox.STATE_UNREADABLE
            with open(path, "w") as handle:
                json.dump(payload, handle)

        return dict(
            artifact_blindfolds(jetbrains_toolbox.RECORDS_NAME, 99),
            **{
                "every bundle unreadable": unreadable_bundles,
                "state.json unreadable at the light's run": state_was_unreadable,
            },
        )

    def items(self, scene: Scene) -> List[str]:
        return [os.path.join(scene.applications, name + ".app") for name, _, _ in self.TOOLS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        name = os.path.splitext(os.path.basename(path))[0]
        self.ide(scene, name, "2026.2.3", "262.10968.9")  # Toolbox swapped the bundle in place


class PkgReceipts(Scenario):
    """Two packages behind upstream by their receipts; the install rewrites each receipt."""

    category = pkg_receipts.CATEGORY
    PACKAGES = ("io.macadmins.Outset", "com.example.widget")

    def receipt(self, scene: Scene, package_id: str, version: str) -> str:
        path = os.path.join(scene.root, "receipts", package_id + ".plist")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            plistlib.dump({"PackageIdentifier": package_id, "PackageVersion": version}, handle)
        return path

    def build(self, scene: Scene) -> None:
        records = []
        for package_id in self.PACKAGES:
            record = dict(
                pkg_receipts.new_record(
                    {
                        "package_id": package_id,
                        "version": "1.0",
                        "location": "/",
                        "install_epoch": 1_700_000_000.0,
                        "receipt_path": self.receipt(scene, package_id, "1.0"),
                        "installer": "",
                    }
                )
            )
            record.update(
                disposition=pkg_receipts.DISPOSITION_COMPARED,
                match=pkg_receipts.MATCH_RECIPE_NAMES_ID,
                recipe="Fixture",
                install_recipe="Fixture",
                upstream_version="1.1",
                currency=cli_tools.CURRENCY_BEHIND,
                blocks=True,
                command="autopkg run local.install.Fixture",
            )
            records.append(record)
        scene.write_artifact(
            pkg_receipts.RECORDS_NAME,
            pkg_receipts.RECORDS_SCHEMA,
            {
                "source": "fixture",
                "error": "",
                "packages": records,
            },
        )
        scene.fail("thirdparty", failure("packages_behind", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def unreadable_receipts(scene: Scene) -> None:
            for path in self.items(scene):
                with open(path, "wb") as handle:
                    handle.write(b"<plist><dict><key>Package")

        def receipts_unread_at_the_light(scene: Scene) -> None:
            path = os.path.join(scene.support, pkg_receipts.RECORDS_NAME)
            with open(path) as handle:
                payload = json.load(handle)
            payload["error"] = "no receipts directory at /var/db/receipts"
            with open(path, "w") as handle:
                json.dump(payload, handle)

        return dict(
            artifact_blindfolds(pkg_receipts.RECORDS_NAME, 99),
            **{
                "every receipt unreadable": unreadable_receipts,
                "receipts unread at the light's run": receipts_unread_at_the_light,
            },
        )

    def items(self, scene: Scene) -> List[str]:
        return [
            os.path.join(scene.root, "receipts", package_id + ".plist")
            for package_id in self.PACKAGES
        ]

    def remedy_item(self, scene: Scene, path: str) -> None:
        package_id = os.path.basename(path)[: -len(".plist")]
        self.receipt(scene, package_id, "1.1")  # the install recorded its new version


class SelfUpdating(Scenario):
    """Two apps behind their own updater's feed; the update rewrites each bundle in place."""

    category = self_updaters.CATEGORY
    APPS = ("Cursor", "Widget")

    def bundle(self, scene: Scene, name: str, version: str) -> str:
        contents = os.path.join(scene.applications, name + ".app", "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump(
                {"CFBundleShortVersionString": version, "CFBundleVersion": version}, handle
            )
        return os.path.dirname(contents)

    def build(self, scene: Scene) -> None:
        records = []
        for name in self.APPS:
            path = self.bundle(scene, name, "1.0")
            record = self_updaters.new_record({"app": name, "path": path, "bundle_id": name}, "")
            record["feed_kind"] = self_updaters.FEED_JSON_VERSION
            record["feed_url"] = "https://example.com/" + name
            record["latest_version"] = "1.1"
            record["state"] = self_updaters.STATE_BEHIND
            records.append(record)
        scene.write_artifact(
            self_updaters.RECORDS_NAME,
            self_updaters.RECORDS_SCHEMA,
            {
                "apps": records,
            },
        )
        scene.fail("thirdparty", failure("apps_behind_own_updater", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def unreadable_bundles(scene: Scene) -> None:
            for path in self.items(scene):
                os.unlink(os.path.join(path, "Contents", "Info.plist"))

        return dict(
            artifact_blindfolds(self_updaters.RECORDS_NAME, 99),
            **{"every bundle unreadable": unreadable_bundles},
        )

    def items(self, scene: Scene) -> List[str]:
        return [os.path.join(scene.applications, name + ".app") for name in self.APPS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        name = os.path.splitext(os.path.basename(path))[0]
        self.bundle(scene, name, "1.1")  # the app's own updater replaced the bundle


class RecipeFeeds(Scenario):
    """Two apps behind their own Sparkle feed while their recipe check said current."""

    category = recipe_feeds.CATEGORY
    APPS = ("Kaleidoscope", "Widget")

    def bundle(self, scene: Scene, name: str, version: str, build: str) -> str:
        contents = os.path.join(scene.applications, name + ".app", "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleShortVersionString": version, "CFBundleVersion": build}, handle)
        return os.path.dirname(contents)

    def build(self, scene: Scene) -> None:
        records = []
        for name in self.APPS:
            path = self.bundle(scene, name, "7.1", "11253")
            entry = {"app": name, "path": path, "recipe": name + ".install"}
            record = recipe_feeds.new_record(entry, "local.install." + name, "current")
            record["installed_version"], record["installed_build"] = "7.1", "11253"
            record["app_feed_url"] = "https://example.com/{}/v7".format(name)
            record["latest_version"], record["latest_build"] = "7.1.1", "11287"
            record["override_path"] = os.path.join(scene.overrides, name + ".install.recipe")
            record["recipe_feed_url"] = "https://example.com/{}/v3".format(name)
            record["recipe_feed_input"] = recipe_feeds.INPUT_OVERRIDE
            record["state"] = recipe_feeds.STATE_STALE
            records.append(record)
        scene.write_artifact(
            recipe_feeds.RECORDS_NAME, recipe_feeds.RECORDS_SCHEMA, {"apps": records}
        )
        scene.fail("thirdparty", failure("recipe_feed_stale", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def unreadable_bundles(scene: Scene) -> None:
            for path in self.items(scene):
                os.unlink(os.path.join(path, "Contents", "Info.plist"))

        return dict(
            artifact_blindfolds(recipe_feeds.RECORDS_NAME, 99),
            **{"every bundle unreadable": unreadable_bundles},
        )

    def items(self, scene: Scene) -> List[str]:
        return [os.path.join(scene.applications, name + ".app") for name in self.APPS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        name = os.path.splitext(os.path.basename(path))[0]
        self.bundle(scene, name, "7.1.1", "11287")  # the override's run installed the release


class AutopkgUpdates(Scenario):
    """Two apps behind the version their recipe check read from the zip it downloaded."""

    category = "autopkg-updates"
    APPS = ("Kaleidoscope", "Widget")

    def bundle(self, scene: Scene, name: str, version: str, build: str) -> str:
        contents = os.path.join(scene.applications, name + ".app", "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleShortVersionString": version, "CFBundleVersion": build}, handle)
        return os.path.dirname(contents)

    def download(self, scene: Scene, name: str) -> str:
        return os.path.join(scene.support, "autopkg-cache", name, "{}-7.1.1.app.zip".format(name))

    def build(self, scene: Scene) -> None:
        checks = [
            {
                "app": name,
                "recipe": name + ".install",
                "target": "local.install." + name,
                "path": self.bundle(scene, name, "7.1", "11253"),
                "installed_version": "7.1",
                "installed_build": "11253",
                "verdict": "update-available",
                "note": "installed 7.1; the recipe offers 7.1.1 (11287) (download)",
                "offered_version": "7.1.1",
                "offered_build": "11287",
                "offered_source": recipe_feeds.OFFER_FROM_DOWNLOAD,
                "offered_path": self.download(scene, name),
                "rate_limited": False,
                "carried_from_utc": "",
            }
            for name in self.APPS
        ]
        scene.write_artifact(
            "recipe-checks.json", resolutions.RECIPE_CHECKS_SCHEMA, {"checks": checks}
        )
        scene.fail("thirdparty", failure("updates_available", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def unreadable_bundles(scene: Scene) -> None:
            for name in self.APPS:
                os.unlink(os.path.join(scene.applications, name + ".app", "Contents", "Info.plist"))

        return dict(
            artifact_blindfolds("recipe-checks.json", 99),
            **{"every bundle unreadable": unreadable_bundles},
        )

    def items(self, scene: Scene) -> List[str]:
        return [self.download(scene, name) for name in self.APPS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        name = os.path.basename(os.path.dirname(path))
        self.bundle(scene, name, "7.1.1", "11287")  # `autopkg run` installed the release


class StagedUpdates(Scenario):
    """Two apps whose Squirrel updater staged a release older than the one installed since."""

    category = staged_updates.CATEGORY
    APPS = ("GitHub Desktop", "Widget")

    def bundle(self, contents_parent: str, version: str) -> str:
        contents = os.path.join(contents_parent, "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump(
                {"CFBundleShortVersionString": version, "CFBundleVersion": version}, handle
            )
        return contents_parent

    def caches(self, scene: Scene) -> str:
        return os.path.join(scene.root, "Caches")

    def staged(self, scene: Scene, name: str) -> str:
        return os.path.join(self.caches(scene), name + ".ShipIt", "update.Fixture", name + ".app")

    def build(self, scene: Scene) -> None:
        for name in self.APPS:
            target = self.bundle(os.path.join(scene.applications, name + ".app"), "3.7.1")
            staged = self.bundle(self.staged(scene, name), "3.7.0")
            request = {
                "bundleIdentifier": name,
                "launchAfterInstallation": False,
                "targetBundleURL": "file://" + urllib.parse.quote(target) + "/",
                "updateBundleURL": "file://" + urllib.parse.quote(staged) + "/",
                "useUpdateBundleName": True,
            }
            shipit = os.path.dirname(os.path.dirname(staged))
            with open(os.path.join(shipit, staged_updates.STATE_FILENAME), "w") as handle:
                json.dump(request, handle)
        records, _ = staged_updates.survey(self.caches(scene))
        scene.write_artifact(
            staged_updates.RECORDS_NAME, staged_updates.RECORDS_SCHEMA, {"updates": records}
        )
        scene.fail("thirdparty", failure("staged_update_older", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def staged_again_unreadable(scene: Scene) -> None:
            # The staged bundles back where they were with no Info.plist: there, so not removed,
            # and with no version to compare, so not measured either.
            for name in self.APPS:
                os.makedirs(os.path.join(self.staged(scene, name), "Contents"))

        return dict(
            artifact_blindfolds(staged_updates.RECORDS_NAME, 99),
            **{"every staged bundle unreadable": staged_again_unreadable},
        )

    def items(self, scene: Scene) -> List[str]:
        return [self.staged(scene, name) for name in self.APPS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        shutil.rmtree(os.path.dirname(path))  # the row's `rm -rf` of the staged update's folder


class AppLeftovers(Scenario):
    """Two launchd agents a removed app left, each naming a program that is gone."""

    category = app_leftovers.CATEGORY
    LABELS = ("com.removed.agent", "com.removed.updater")

    def agents(self, scene: Scene) -> str:
        return os.path.join(scene.root, "LaunchAgents")

    def build(self, scene: Scene) -> None:
        os.makedirs(self.agents(scene))
        for label in self.LABELS:
            with open(os.path.join(self.agents(scene), label + ".plist"), "wb") as handle:
                plistlib.dump(
                    {"Label": label, "Program": os.path.join(scene.root, "gone", label)}, handle
                )
        with unittest.mock.patch.object(app_removal, "LAUNCHD_DIRECTORIES", (self.agents(scene),)):
            document = app_leftovers.survey([], {})
        scene.write_artifact(app_leftovers.RECORDS_NAME, app_leftovers.RECORDS_SCHEMA, document)
        scene.fail("thirdparty", failure("app_leftover_running", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        return artifact_blindfolds(app_leftovers.RECORDS_NAME, 99)

    def items(self, scene: Scene) -> List[str]:
        return [os.path.join(self.agents(scene), label + ".plist") for label in self.LABELS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        os.unlink(path)  # the row's `launchctl bootout` and `rm` of the plist


class Rosetta(Scenario):
    """Two Intel-only tools whose overrides set an amd64 architecture input."""

    category = rosetta.CATEGORY
    TOOLS = ("git-lfs", "widget")

    @staticmethod
    def header(cpu: int) -> bytes:
        """A thin mach_header_64: magic, cputype, cpusubtype, filetype, then four zero words."""
        return b"\xcf\xfa\xed\xfe" + struct.pack("<IIIIIII", cpu, 0, 2, 0, 0, 0, 0)

    def tool(self, scene: Scene, name: str) -> str:
        return os.path.join(scene.root, "rosetta-bin", name)

    def build(self, scene: Scene) -> None:
        repos = os.path.join(scene.root, "RecipeRepos")
        recipe_dir = os.path.join(repos, "com.github.autopkg.example-recipes", "tools")
        os.makedirs(recipe_dir)
        os.makedirs(os.path.join(scene.root, "rosetta-bin"))
        index: Dict[str, Any] = {"identifiers": {}, "shortnames": {}}
        stems: Dict[str, Tuple[str, str]] = {}
        tools = []
        for name in self.TOOLS:
            identifier = "com.example.download." + name
            with open(os.path.join(recipe_dir, name + ".download.recipe"), "wb") as handle:
                plistlib.dump(
                    {
                        "Identifier": identifier,
                        "Input": {"BITS": "amd64"},
                        "Process": [{"Processor": "URLDownloader", "Arguments": {"url": "%BITS%"}}],
                    },
                    handle,
                )
            index["identifiers"][identifier] = {
                "repo": "autopkg/example-recipes",
                "path": "tools/{}.download.recipe".format(name),
            }
            override = os.path.join(scene.root, name + ".install.recipe")
            with open(override, "wb") as handle:
                plistlib.dump({"ParentRecipe": identifier, "Input": {"BITS": "amd64"}}, handle)
            stems[resolution_model.normalize_shortname(name + ".install")] = (override, "")
            with open(self.tool(scene, name), "wb") as handle:
                handle.write(self.header(rosetta.CPU_X86_64))
            tools.append(
                {"name": name, "path": self.tool(scene, name), "install_recipe": name, "owner": ""}
            )
        records, counts, note = rosetta.survey(
            [],
            {},
            scene_provenance(),
            tools,
            {tool["path"]: rosetta.read_slices(tool["path"]) for tool in tools},
            stems,
            {},
            index,
            repos,
            os.path.join(scene.root, "absent.plist"),
        )
        assert [record["state"] for record in records] == [rosetta.STATE_FIXABLE] * 2, records
        scene.write_artifact(
            rosetta.RECORDS_NAME,
            rosetta.RECORDS_SCHEMA,
            {"installs": records, "counts": counts, "rosetta_preference_note": note},
        )
        scene.fail("thirdparty", failure("rosetta_fixable", self.category, 2))
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for path in self.items(scene):
            self.remedy_item(scene, path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def executables_unreadable(scene: Scene) -> None:
            # Each tool's path still there, as a directory: present, so not removed, and with
            # no header to read, so not measured either.
            for name in self.TOOLS:
                os.unlink(self.tool(scene, name))
                os.makedirs(self.tool(scene, name))

        return dict(
            artifact_blindfolds(rosetta.RECORDS_NAME, 99),
            **{"every executable unreadable": executables_unreadable},
        )

    def items(self, scene: Scene) -> List[str]:
        return [self.tool(scene, name) for name in self.TOOLS]

    def remedy_item(self, scene: Scene, path: str) -> None:
        del scene
        with open(path, "wb") as handle:  # the arm64 build `autopkg run` installed
            handle.write(self.header(rosetta.CPU_ARM64))


class AutopkgCache(Scenario):
    """autopkg's own cache over a 4 MB threshold: three recipe folders of 2 MB each.

    One line per folder, then the clear-all pair on the cache root. The remedy is what
    `clear-cache all` does: every entry under the root goes and the root stays.
    """

    category = operator_cache.CATEGORY
    FOLDERS = ("com.example.pkg.A", "com.example.pkg.B", "com.example.pkg.C")

    def folder(self, scene: Scene, identifier: str) -> str:
        return os.path.join(scene.operator_cache, identifier)

    def build(self, scene: Scene) -> None:
        scene.config["autopkg"]["operator_cache_threshold_gb"] = 0.004
        for identifier in self.FOLDERS:
            path = os.path.join(self.folder(scene, identifier), "{}.pkg".format(identifier))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as handle:
                handle.write(b"x" * 2_000_000)
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        for name in os.listdir(scene.operator_cache):
            shutil.rmtree(os.path.join(scene.operator_cache, name))

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def cache_is_a_file(scene: Scene) -> None:
            # Where the cache should be, something that does not list: no total exists.
            shutil.rmtree(scene.operator_cache)
            with open(scene.operator_cache, "w") as handle:
                handle.write("not a cache")

        return {"cache root does not list": cache_is_a_file}

    # No `items`: any line re-checks the whole category, because its condition is the total, so
    # no line clears alone. `test_operator_cache.SceneTests` covers a line's re-check.


class BuildCache(Scenario):
    """One build or tool cache over a 1 MB threshold, as light 3 left it: its location in
    `cache-locations.json` (asked) or Bazel's default root (read), and its survey in
    `build-caches.json`. The remedy is what the tool's own command does."""

    tool = ""

    def __init__(self, tool: str) -> None:
        self.tool = tool
        self.category = build_caches.CATEGORY_BY_TOOL[tool]

    def root(self, scene: Scene) -> str:
        if self.tool == "bazel":
            return os.path.join(cache_locations.BAZEL_DEFAULT_PARENT, "_bazel_scene")
        return os.path.join(scene.root, "{}-cache".format(self.tool))

    def build(self, scene: Scene) -> None:
        scene.config["caches"] = {
            "{}_threshold_gb".format(tool): 0.001 for tool in build_caches.TOOLS
        }
        root = self.root(scene)
        if self.tool == "bazel":
            # An output base whose checkout is gone: listed at any size.
            gone = os.path.join(scene.root, "gone-checkout")
            base = os.path.join(root, "0" * 32)
            os.makedirs(os.path.join(base, "execroot"))
            with open(os.path.join(base, "README"), "w") as handle:
                handle.write("WORKSPACE: {}\n".format(gone))
            payload = os.path.join(base, "execroot", "blob")
        else:
            payload = os.path.join(root, "blob")
            os.makedirs(root)
            binary = os.path.join(scene.binaries, self.tool)
            scene.write_artifact(
                cache_locations.LOCATIONS_NAME,
                cache_locations.LOCATIONS_SCHEMA,
                {
                    "tools": {
                        self.tool: {
                            "tool": self.tool,
                            "binary": binary,
                            "identity": [binary, 1, 1],
                            "asked_epoch": int(time.time()),
                            "location": root,
                            "error": "",
                        }
                    }
                },
            )
        with open(payload, "wb") as handle:
            handle.write(b"x" * 2_000_000)
        located = cache_locations.locations(scene.support, (), ask=False)[self.tool]
        build_caches.publish(scene.support, [build_caches.survey_one(self.tool, located, 10**6)])
        scene.publish_light_view()

    def remedy(self, scene: Scene) -> None:
        root = self.root(scene)
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if os.path.isdir(path):
                shutil.rmtree(path)
            else:
                os.remove(path)

    def blindfolds(self) -> Dict[str, Callable[[Scene], None]]:
        def root_is_a_file(scene: Scene) -> None:
            # Where the cache should be, something that does not list.
            shutil.rmtree(self.root(scene))
            with open(self.root(scene), "w") as handle:
                handle.write("not a cache")

        found = dict(artifact_blindfolds(build_caches.SURVEY_NAME, 99))
        if self.tool == "bazel":
            found["output root does not list"] = root_is_a_file
        else:
            found.update(artifact_blindfolds(cache_locations.LOCATIONS_NAME, 99))
        return found

    # No `items`: as autopkg-cache, any line re-checks the whole category.


def scene_provenance() -> Any:
    """An available provenance index with nothing in it; no app is in this scenario."""
    return {
        "available": True,
        "reason": "",
        "architectures": {},
        "requires_native": set(),
        "web_apps": {},
        "unreadable_paths": set(),
    }


SCENARIOS: Dict[str, Scenario] = {
    scenario.category: scenario
    for scenario in (
        Dependencies(),
        MacAppStore(),
        GitRepos(),
        DuplicateRecipeRepos(),
        ReferenceClones(),
        Terraform(),
        PreCommit(),
        AutopkgRepos(),
        AutopkgOverrides(),
        AutopkgRecipes(),
        UnusedApps(),
        CliTools(),
        CliToolRepos(),
        JetBrainsToolbox(),
        PkgReceipts(),
        SelfUpdating(),
        RecipeFeeds(),
        AutopkgUpdates(),
        StagedUpdates(),
        AppLeftovers(),
        Rosetta(),
        AutopkgCache(),
        BuildCache("bazel"),
        BuildCache("go"),
        BuildCache("pip"),
        BuildCache("npm"),
    )
}
