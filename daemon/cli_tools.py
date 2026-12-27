"""Command-line tools on the search path: what is installed, and at what version.

Light 3 walks `app_dirs` for `.app` bundles, so a bare binary has always been invisible to it -
`glab` at /usr/local/bin/glab is not a bundle and has never been considered. That is the whole
reason a three-month-old CLI can sit there unnoticed while every app on the machine is accounted
for.

Reading the *installed* version is the part that looked hard and mostly is not:

  * A Go binary has its module version in a buildinfo blob, as plain tab-separated text after
    a `\\xff Go buildinf:` magic. Scanning for `\\nmod\\t` gets it **without executing anything**,
    which is the preferable answer whenever it is available - `glab` reports v1.92.1 and `gh`
    v2.93.0 this way.
  * Everything else gets `--version` and one regex. An earlier draft of the plan feared "four
    formats, four regexes that rot"; in practice a single `(\\d+(?:\\.\\d+)+)` over the first line
    handles `glab 1.92.1 (fcecef55)`, `gh version 2.93.0`, `ripgrep 15.1.0 (rev ...)` and
    `jq-1.7.1` alike. The formats differ; the first version-shaped token in them does not.

Two details that cost real debugging time and are worth keeping written down. `ffmpeg` prints its
banner to **stderr**, so a stdout-only read returns nothing; both streams are searched. And the
search path is configured rather than inherited, because a launchd agent gets
`/usr/bin:/bin:/usr/sbin:/sbin` - neither `~/bin` nor `/usr/local/bin` is on it, so inheriting
would find none of the tools that actually go stale.

Deciding whether a version is *old* needs the newest-upstream figure, which comes from the
`.download` recipe a tool already resolves to: `autopkg run <recipe>.download --check` runs the
recipe's info provider, which sets `%version%` from the upstream release before `EndOfCheckPhase`,
and reports it without installing anything - decision 35. `check_upstream` is the only function
here that needs the network, and it is separable on purpose. Everything above it answers "what is
installed and which recipe owns it" offline; a check that cannot resolve a version leaves that
tool `unknown`, and `munkipkg`, which no recipe in the org publishes, is skipped entirely. Both
stay reports, because no light's verdict may depend on a network call succeeding.
"""

import datetime
import errno
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import time
from typing import Any, Callable, Dict, List, Mapping, NotRequired, Optional, Set, Tuple, TypedDict

import app_provenance
import artifacts
import binary_version
import categories
import download_gate
import download_versions
import dtcommon
import footprint
import github_budget
import munki_managed
import nvm_mirror
import override_download
import progress
import recipe_index
import resolution_model
import transfer_bytes
import version_memo

# Tools worth tracking by default: a starting set for a Mac admin, not an attempt at everything on
# the path. `$PATH` has hundreds of binaries and inventorying all of them is noise, not coverage.
TRACKED_DEFAULT = ("claude", "gh", "glab", "jq", "rg", "yq", "ffmpeg", "munkipkg")
# Explicit rather than inherited; see the module docstring on launchd's minimal PATH.
# Fallback only, for when the shell cannot be asked. This is a guess at a sensible order and has
# never matched a real PATH: see shell_search_path, and note that a login shell runs path_helper
# which puts the system directories first whatever a dotfile does afterwards.
SEARCH_PATH_DEFAULT = (
    "~/bin",
    # Where self-updating tools put their shim. `claude` is here and nowhere else, so without
    # this entry adding it to TRACKED_DEFAULT would find nothing - the two go together.
    "~/.local/bin",
    "/usr/local/bin",
    "/opt/homebrew/bin",
    "/usr/bin",
    "/bin",
)
# Tools that update themselves, mapped to the command that does it. Explicit rather than
# inferred: guessing an update verb means running something arbitrary, and decision 7's whole
# point is that we do not do that. The verdict for these is `confirm`, never `auto` - unlike an
# autopkg install the vendor's updater has no parent trust info and no signature check, the
# same reasoning as downtime task 9 in docs/common-downtime-tasks.md.
#
# Being self-updating does NOT mean unmanageable, which is the correction in decision 38: an
# installer that survives running over an older install is a management mechanism.
SELF_UPDATE_COMMANDS = {"claude": "claude update"}
# Binary names whose same-named recipe in the org is a *different product*. Matching on name is
# a heuristic and a wrong match is silent, which is worse than no match: the org's `claude`
# recipe downloads Claude Desktop from downloads.claude.ai, while `claude` on the path is the
# Claude Code CLI. Comparing one's version against the other's is meaningless, so the match is
# refused outright and the tool falls back to its own update verb.
# Where a name matches a recipe for entirely different software. Reported rather than matched:
# a wrong match promises a one-command fix that would install somebody else's product.
RECIPE_COLLISIONS = {
    "claude": "the org's `claude` recipe is Claude Desktop, not the CLI; the CLI's own recipe "
    "would delete the version symlink `claude update` maintains",
    "dialog": "the org's `Dialog` recipe is a French telephony app; this is swiftDialog "
    "(au.csiro.dialog), published as `swiftDialog`",
    "github": "this is a shim into GitHub Desktop.app, a GUI app; the `github` recipe packages "
    "that app rather than a CLI",
    "ggrep": "a symlink to Apple's BSD /usr/bin/grep, not GNU grep - a broken alias, not a "
    "packaging gap",
    "amp": "Sourcegraph Amp, distributed through npm under a commercial license and "
    "self-updating in place",
    "ruby": "an orphaned Homebrew portable-ruby with Homebrew itself uninstalled - a cleanup "
    "item, not a recipe gap",
    "gem": "part of the orphaned portable-ruby; see `ruby`",
    "bundle": "part of the orphaned portable-ruby; see `ruby`",
    "bundler": "part of the orphaned portable-ruby; see `ruby`",
}
# Named for the convergence window rather than for this file, the same rule decision 85 follows,
# so re-thinking churn moves one number. CLI tooling is the tightest window in decision 36's
# prior; one hour is provisional until churn.jsonl can settle it. What it buys is that a repeat
# manual re-scan costs nothing, which is the difference between a light answering in 1.5s and
# one answering in 8s.
TIGHTEST_CONVERGENCE_WINDOW_SECONDS = 60 * 60
# How much of that window one tool's entry may lose, so eighteen of them do not expire in the
# same instant. Every figure is fetched in one stage, so without this they share one clock: a
# gap longer than the window retires the whole cohort at once and the next run pays for all of
# them - the difference between an 8.6s light and a 112.4s one on the same machine. The offset
# is derived from the tool's name, so it is the same on every run rather than re-rolled into a
# different herd, and it only ever shortens a window: nothing is served staler than the hour
# above promises.
UPSTREAM_SPLAY_FRACTION = 0.25
UPSTREAM_CACHE_FILENAME = "cli-upstream-versions.json"
# Which light's progress these stages belong to, and what to call the one that costs minutes.
# Taken from `categories` rather than spelled again here, so a count can only ever be filed
# against a square that exists.
LIGHT_KEY = categories.LIGHT_THIRDPARTY
UPSTREAM_STAGE = "upstream versions"
INVENTORY_FILENAME = "cli-tools.json"
CODESIGN = "/usr/bin/codesign"
SIGNING_TIMEOUT = 10
# What a signature can and cannot tell us about a bare binary. `adhoc` means no verifiable
# publisher - which covers a local build *and* an unsigned release tarball, and those want
# opposite responses. So this is reported, never inferred from: `jq` and `rg` here are adhoc
# release downloads, while `ffmpeg` is a local build with --enable-nonfree, and nothing in the
# signature distinguishes them.
SIGNING_ADHOC = "adhoc"
SIGNING_UNSIGNED = "unsigned"
# Apple's system-software identity, which has no Team ID at all. Without this the OS's own
# binaries read as `unsigned` - indistinguishable from a random blob - and a tool Apple ships and
# patches is reported as third-party work somebody here has to close. macOS has shipped `jq` at
# /usr/bin/jq since Sequoia, which is where this surfaced. Same discriminator app_provenance
# uses; see the note there about why `Software Signing` alone is not enough for a *bundle*, and
# why it is enough here: nothing hand-downloads a binary into /usr/bin.
SIGNING_APPLE_OS = "apple-os"
# `codesign -dv` emits this line only for a platform binary — Apple's own, signed as part of the
# OS. It is a better marker than the authority: it needs no extra verbosity, and it says exactly
# the thing worth knowing rather than something the thing implies. Measured on this machine:
# present on /usr/bin/jq and /usr/bin/git, absent on every binary in ~/bin and /usr/local/bin.
PLATFORM_BINARY_MARKER = "Platform identifier="
# Where the OS keeps binaries it owns. A copy found here is Apple's to update, never ours.
SYSTEM_BINARY_DIRS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
# The signing identifier of Apple's developer-tool shim: `/usr/bin/git`, `python3`, `pip3`, `make`
# and 74 more hard links to one file, which run the developer directory's copy. On a Mac without
# the Command Line Tools, running one opens their installer, so no version is ever read by
# running it (`developer_shim`). Measured with `codesign -dv` on /usr/bin/git and /usr/bin/python3.
XCODE_TOOL_SHIM_IDENTIFIER = "com.apple.dt.xcode_select.tool-shim-public"
# Apple-owned path entries that are not the four above: cryptex mounts and the internal
# bootstrap. Excluded by marker rather than by exact path because the cryptex paths contain a
# generated component and change between releases.
EXCLUDED_PATH_MARKERS = ("Cryptexes", "/var/run/com.apple.security", "/Library/Apple/")
# Version reading lives in binary_version, which the osquery extensions import too. The split
# there is an execution boundary: they get the byte scan, this module gets the exec fallback.
SOURCE_BUILDINFO = binary_version.SOURCE_BUILDINFO
SOURCE_FLAG = binary_version.SOURCE_FLAG
SOURCE_NONE = binary_version.SOURCE_NONE
# Decision 35: a bare binary's currency is answered by its `.download` recipe, never `.install`.
CHECK_RECIPE_TYPE = "download"
# -vv is what makes the resolved %version% visible - autopkg pprints every processor's Output dict
# at verbosity 2. Not -vvv: that also dumps the whole recipe environment, GITHUB_TOKEN and all.
CHECK_VERBOSITY = "-vv"
CHECK_TIMEOUT = 300
# The version out of one of those pprinted dicts. pprint gives a wide dict one pair per line and
# never splits a value that contains no newlines, so a version string arrives on one line intact.
UPSTREAM_VERSION = re.compile(r"""["']version["']:\s*["']([^"']+)["']""")
# GitHub refusing autopkg for its rate limit, which `github_refusal` looks for on a line that also
# names GitHub. `GitHubReleasesInfoProvider` raises `Unexpected GitHub API status code {status}.`
# for every status but 200 (read in /Library/AutoPkg/autopkglib/GitHubReleasesInfoProvider.py);
# 403 and 429 are the two GitHub documents for an exhausted primary or secondary limit, and `rate
# limit` is GitHub's own wording in a refusal's body, for a processor that relays the body. A
# vendor's 403 - a CDN refusing a download - does not name GitHub and stays an ordinary error.
GITHUB_REFUSAL = re.compile(r"status code (?:403|429)\b|rate limit", re.IGNORECASE)
# What a kept figure and a refused recipe check are marked with, in the artifacts and the rows.
GITHUB_RATE_LIMIT_NOTE = github_budget.RATE_LIMIT_NOTE
CURRENCY_CURRENT = "current"
CURRENCY_BEHIND = "behind"
CURRENCY_UNKNOWN = "unknown"
# The upstream figure's source when the `--check` run's own output stated it; the others are
# download_versions.SOURCE_*, read from the artifact the run left in the cache.
UPSTREAM_FROM_CHECK_OUTPUT = "check-output"
# The tool resolves to a binary Apple signs as part of macOS, so no comparison is made.
# Not `unknown`, which claims a lookup was attempted and failed: this one is never asked.
CURRENCY_OS_OWNED = "os-owned"
# A version manager's tool whose upstream figure is the newest of another release line: compared,
# and not behind, because the manager installs within the line the operator picked.
CURRENCY_OTHER_LINE = "other-line"


# How a tool reached its recipe, strongest first. A recipe naming the package whose receipt
# installed the file is evidence about this file; a name is a guess about every file so called,
# and `git` matched the git-osx-installer recipe by name while its receipt was AppleGit's.
MATCH_RECEIPT_PACKAGE = "receipt-package"
MATCH_NAME = "name"
MATCH_ALIAS = "alias"
# Recipe-map states of an app somebody other than autopkg keeps current, and what a tool
# shipped inside such an app is told. checks_autopkg's COVERED_ELSEWHERE_STATES, spelled again
# because that module imports this one; a test checks the two sets are equal.
OWNER_MUNKI = "munki_managed"
# A tool reached through a version manager's own currency recipe rather than by name.
MATCH_MANAGER = "version-manager"
OWNER_NOTES = {
    "mac_app_store": "the App Store updates it",
    "apple_bundled": "macOS ships and updates it",
    "toolbox_managed": "JetBrains Toolbox updates it",
    OWNER_MUNKI: "munki manages it; currency is munki's job",
    "in_house": "it is built in-house, so there is no upstream to compare",
    "updates_itself": "Downtimer's own updater keeps it current",
    "updates_off": "Downtimer's own updater is turned off",
}


class ManagerLink(TypedDict):
    """A search-path symlink into a version manager's tree: the link, and the path it names
    relative to the version directory (`bin/npm`), so an update can name the same file in the
    next version's directory."""

    link: str
    within: str


class ManagerTree(TypedDict):
    """Where a version manager keeps the copy of a tool that runs: `version_manager_for`."""

    # The manager's own directory, which contains the script a shell sources (`~/.nvm/nvm.sh`).
    home: str
    # The tree's first directory below its root that the real file is inside: one installed
    # version for a tree of versions (`~/.nvm/versions/node/v26.13.1`), the root itself for a
    # directory of shims (`~/.tfenv/bin`).
    version_dir: str
    # Every name on the search path that is a symlink into `version_dir`, so an update can
    # re-point them; filled for the survivor of `collapse_aliases` from every name it absorbs.
    links: List[ManagerLink]
    # The manager's download mirror, redacted by `nvm_mirror.redact`, "" when none is named. The
    # raw value is never recorded: `mirror_for_record` reads it again for the index fetch.
    mirror: str
    # Where the mirror came from: nvm_mirror.SOURCE_PREFERENCE, SOURCE_LOGIN_SHELL or "".
    mirror_source: str
    # The currency recipe's figure, kept beside a mirror's that replaced it as `upstream_version`,
    # so the two can be compared on the row; "" when no mirror figure replaced it.
    recipe_version: str
    # Filled when the installed version is newer than the mirror's newest on its line.
    mirror_note: str
    # The mirror's newest release on a later line than the installed one, "" when none.
    mirror_newer_line: str


class CliTool(TypedDict):
    """One tracked tool: where it is, what version, how that was determined."""

    name: str
    path: str
    version: str
    version_source: str
    module: str
    recipe: str
    # The shortname of the `.install` recipe specifically, which is not always `recipe` and is
    # not derivable from it. `recipe` is the key the tool matched under - `autopkg`, `ffmpeg` -
    # while the install that exists is `AutoPkg-Release.install` or `FFmpeg-arm64.install`.
    # Composing `<recipe>.install` offered a command for a recipe that does not exist.
    install_recipe: str
    recipe_types: List[str]
    # The `.download` recipe the operator's own override parents onto, by identifier, which the
    # upstream check runs instead of `<recipe>.download`; "" where no override reaches one, and
    # the check then runs by name as before (`pin_downloads`).
    download_identifier: str
    # The operator's `.install` override's string inputs, passed to that check as `-k KEY=VALUE`
    # so it downloads the file the override installs (gh's arm64 zip, not the recipe's default
    # amd64); {} where no `.install` override is found (`pin_downloads`).
    download_inputs: NotRequired[Dict[str, str]]
    # The vendor's own update command, filled only when no recipe owns the tool. Reported for
    # a human to run: it has no parent trust info and no signature check, so its verdict is
    # `confirm`, never `auto`.
    self_update: str
    # Team ID, `adhoc` or `unsigned`. Reported so a reader can see whether the installed binary
    # even came from the publisher whose recipe it is being compared against.
    signing: str
    # Other names on the search path that are this same file, reached through a symlink. Not
    # copies: one file, several names, so one row with the names beside it rather than a row
    # each claiming to be behind upstream.
    aliases: List[str]
    # Every other copy along the search order, with its version. What runs is `path`; these are
    # the ones that do not, which is exactly what makes them worth reporting.
    other_copies: List[Dict[str, str]]
    # Where the OS ships this same tool, when it does and the tracked copy is a different file.
    os_bundled_at: str
    # That copy's version, so "redundant" can be a comparison rather than an assumption.
    os_bundled_version: str
    # Where this copy sits in the configured search order, and whether the org publishes a
    # recipe type that installs. Together they decide whether "behind" is closable: an install
    # that writes to a directory later in the path is shadowed by the copy already found.
    path_precedence: int
    installable_types: List[str]
    # Types that produce an installer but do not run it, so they are not one command away.
    buildable_types: List[str]
    # Whether a *configured* repo publishes the .download used for the currency check, and a
    # human-readable reason when something is reported but unusable.
    recipe_available: bool
    recipe_note: str
    # Both filled only by check_upstream, which needs the network; "" everywhere else.
    upstream_version: str
    currency: str
    # Filled only when GitHub refused this run's ask: the line autopkg printed, and the date the
    # figure in `upstream_version` was fetched when one was kept from an earlier ask, else "".
    upstream_refused: str
    upstream_carried_from_utc: str
    # Filled when a pkg receipt answered for this file and was not taken, saying whose package it
    # is and what the binary is signed as; see `receipt_refusal`. "" when no receipt was refused.
    receipt_refused: str
    # The package id of the receipt `version` came from, "" for any other source. It is what
    # picks the tool's package out of a download that contains several.
    receipt_package: str
    # Where `upstream_version` was read: UPSTREAM_FROM_CHECK_OUTPUT or a `download_versions`
    # source. "" when there is no figure, and then `upstream_unread` says why the download that
    # `--check` left behind did not answer either.
    upstream_source: str
    upstream_unread: str
    # When `upstream_version` was read from the download, for a figure `version_memo` answered
    # without opening the file; "" when this run read it or it came from anywhere else.
    upstream_memo_utc: str
    # The recipe-map state of the app bundle this file really lives in, when that state says
    # somebody other than autopkg keeps the app current (`OWNER_NOTES`); "" otherwise. Such a
    # tool is matched to no recipe and asked nothing upstream, exactly as the app is not.
    owner: str
    # What matched `recipe`: MATCH_RECEIPT_PACKAGE, MATCH_NAME, MATCH_ALIAS or MATCH_MANAGER;
    # "" for no match.
    recipe_match: str
    # Filled when `owner` is a key of VERSION_MANAGERS: where that manager keeps this copy.
    manager: Optional[ManagerTree]
    # The resolved file's Mach-O slices by name, `arm64`, `x86_64`, `arm64e`, read from its
    # header by `rosetta.read_tools` before the inventory is published; [] when none read.
    architectures: List[str]
    # Light 3's cooldown decision for a tool behind its recipe (`release_holds`); absent when
    # neither the cooldown nor a scanner report applies.
    release_hold: NotRequired[Dict[str, Any]]


class ReceiptFamily(TypedDict):
    """The recipe family a recipe naming a package id reaches: pkg_receipts.receipt_families."""

    # The lookup entry, as recipe_index.build_lookup returns it, and the key it was found under.
    types: Dict[str, List[Any]]
    key: str
    # The recipe file whose text names the package.
    evidence: str


class Orphan(TypedDict):
    """A launcher on the search path whose target is gone: `orphan_verdict`'s two kinds."""

    path: str
    kind: str
    # The missing path: a symlink's first hop as written, or the wrapper's invoked program.
    target: str


class PathDuplicate(TypedDict):
    """One directory the operator's PATH lists more than once, with its 1-based positions."""

    entry: str
    count: int
    positions: List[int]


Runner = Callable[[List[str], int], Tuple[int, str, str]]

# How the operator's own shell is asked what its PATH is. Login *and* interactive, because
# both files matter and they disagree: /etc/zprofile runs path_helper, which puts the system
# directories first, and ~/.zshrc then adds whatever it adds - on this machine
# `export PATH=$PATH:~/bin`, an append, which puts ~/bin near the end rather than the front.
# The same spawn prints nvm's mirror variable on the line before PATH, so learning where nvm
# downloads from costs no second shell: measured 0.02s either way. PATH stays the last line, which
# is the line read, and the mirror's line is read only by its prefix.
LOGIN_SHELL_PATH_ARGV = (
    "/bin/zsh",
    "-l",
    "-i",
    "-c",
    'printf "%s\\n" "NVM_NODEJS_ORG_MIRROR=${NVM_NODEJS_ORG_MIRROR-}" "$PATH"',
)
LOGIN_SHELL_MIRROR_PREFIX = nvm_mirror.VARIABLE + "="
LOGIN_SHELL_TIMEOUT = 20
# The mirror variable as the last login-shell read printed it; None until a read succeeded.
_login_shell_mirror: Optional[str] = None
# The order the last inventory actually used, so the publisher records the same one it resolved
# against rather than asking the shell a second time and risking a different answer. The
# duplicates and orphans are the same pass's, kept for the publisher for the same reason.
_resolved_search_path: List[str] = []
_search_path_duplicates: List[PathDuplicate] = []
_orphans: List[Orphan] = []


def resolved_search_path() -> List[str]:
    return list(_resolved_search_path)


def search_path_duplicates() -> List[PathDuplicate]:
    return list(_search_path_duplicates)


def found_orphans() -> List[Orphan]:
    return list(_orphans)


def shell_search_path(runner: Runner = dtcommon.run) -> Tuple[List[str], str]:
    """(the operator's real PATH, in order) or ([], reason) when it cannot be read.

    Asked of the shell rather than assumed, because assuming it was wrong in the way that
    matters. A hardcoded list had `~/bin` first; the real order has it 18th, behind /usr/bin -
    so `jq` resolves to Apple's copy and the audited one never runs. Every claim built on the
    assumed order was wrong, including which of two copies a command would replace.

    `os.environ["PATH"]` is not the answer either: under launchd the daemon inherits launchd's
    PATH, not a terminal's.

    This does execute the operator's shell profile. That is a real cost, and the reason it is
    acceptable here is that the question being asked - "what would my shell run" - has no answer
    that does not involve the files that decide it.
    """
    entries, error = shell_path_entries(runner)
    return first_occurrences(entries), error


def shell_path_entries(runner: Runner = dtcommon.run) -> Tuple[List[str], str]:
    """(every PATH entry the shell reports, in order and with repeats, trimmed) or ([], reason)."""
    code, stdout, stderr = runner(list(LOGIN_SHELL_PATH_ARGV), LOGIN_SHELL_TIMEOUT)
    if code != 0:
        return [], "shell PATH unreadable: {}".format((stderr or stdout).strip()[:120])
    raw = stdout.strip().splitlines()
    if not raw:
        return [], "shell returned no PATH"
    global _login_shell_mirror
    # The line before PATH, and only by its prefix: a dotfile's own output never matches it.
    previous = raw[-2] if len(raw) > 1 else ""
    _login_shell_mirror = (
        previous[len(LOGIN_SHELL_MIRROR_PREFIX) :]
        if previous.startswith(LOGIN_SHELL_MIRROR_PREFIX)
        else ""
    )
    # A list comprehension trimming each entry and dropping the empty ones.
    entries = [without_trailing_separator(directory.strip()) for directory in raw[-1].split(":")]
    return [entry for entry in entries if entry], ""


def first_occurrences(entries: List[str]) -> List[str]:
    """`entries` with each repeat dropped: the first occurrence wins, as it does in the shell."""
    seen: List[str] = []
    for entry in entries:
        if entry not in seen:
            seen.append(entry)
    return seen


def duplicated_entries(entries: List[str]) -> List[PathDuplicate]:
    """Every entry listed more than once, in order of first appearance, with its positions.

    The shell resolves at the first hit, so a repeat changes nothing that runs; what it shows is
    a startup file appending without checking, which only the operator's dotfiles can change.
    """
    positions: Dict[str, List[int]] = {}
    for position, entry in enumerate(entries, start=1):
        positions.setdefault(entry, []).append(position)
    # A list comprehension over the entries seen more than once, in first-appearance order.
    return [
        {"entry": entry, "count": len(where), "positions": where}
        for entry, where in positions.items()
        if len(where) > 1
    ]


def without_trailing_separator(directory: str) -> str:
    """`directory` with trailing slashes removed, `/` itself kept, and nothing else touched.

    Every consumer compares against os.path.dirname, which never ends in a slash, so
    `/opt/homebrew/bin/` otherwise matches no tool found in it. `os.path.normpath` is not the
    trim: it folds `/a/b/../c` to `/a/c`, while the shell hands the entry to the kernel, which
    takes `..` from wherever the symlink `b` points.
    """
    trimmed = directory.rstrip("/")
    return trimmed or ("/" if directory.startswith("/") else "")


# Directories whose executables are launchers a manager writes and owns, never tools of their own.
# JetBrains Toolbox writes `gateway`, `goland`, `idea` and `pycharm` here, each a generated
# script opening an IDE it keeps current; discovery found them on the path and the window offered
# `autopkg repo-add` to version-check Toolbox's own launchers. The IDEs are the JetBrains
# category's, by *A Toolbox-installed IDE is Toolbox's to update*.
MANAGER_LAUNCHER_DIRS = {
    "~/Library/Application Support/JetBrains/Toolbox/scripts": "JetBrains Toolbox",
}


class VersionManager(TypedDict):
    """One version manager: where its files are, and what may be compared for its tools."""

    # Its own directory, `~`-relative, and the trees below the home folder it writes. A tool
    # whose real file is inside one is the manager's copy.
    home: str
    trees: Tuple[str, ...]
    # Its own executable, for an install outside the home folder: its shims sit beside it.
    beside: str
    # The names of the shims it writes beside `beside`. A file there is the manager's only when
    # it has one of these names and is a script: `~/bin` holds a link to tfenv, and reading
    # "beside tfenv" as ownership filed `~/bin/ffmpeg`, a plain Mach-O, as tfenv's copy.
    beside_shims: Tuple[str, ...]
    # Tool name -> the identifier of the `.download` recipe whose figure is the release line
    # this manager installs from, read from the recipe and named here, never matched by name.
    currency_recipes: Dict[str, str]
    # How many leading version components name a release line: Node's is its major.
    line_parts: int
    # The variable naming its download mirror, "" when it has none.
    mirror_variable: str


# Measured on this Mac on 2026-12-04: nvm (`~/bin/node` and `~/bin/npm` link into
# `~/.nvm/versions/node/v26.13.1`) and tfenv (`~/bin/terraform` links to `~/.tfenv/bin`'s shim).
# The others are their documented default layouts, absent here, so ownership is all they get.
# `com.github.smithjw.download.node` reads `https://nodejs.org/dist/latest/`, the newest release
# nodejs.org publishes, which is a fact about Node releases whichever installer then fetches one.
VERSION_MANAGERS: Dict[str, VersionManager] = {
    "nvm": {
        "home": "~/.nvm",
        "trees": ("~/.nvm/versions/node",),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {"node": "com.github.smithjw.download.node"},
        "line_parts": 1,
        "mirror_variable": "NVM_NODEJS_ORG_MIRROR",
    },
    "tfenv": {
        "home": "~/.tfenv",
        "trees": ("~/.tfenv/bin", "~/.tfenv/versions"),
        "beside": "tfenv",
        "beside_shims": ("terraform",),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
    "asdf": {
        "home": "~/.asdf",
        "trees": ("~/.asdf/installs", "~/.asdf/shims"),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
    "mise": {
        "home": "~/.local/share/mise",
        "trees": ("~/.local/share/mise/installs", "~/.local/share/mise/shims"),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
    "pyenv": {
        "home": "~/.pyenv",
        "trees": ("~/.pyenv/versions", "~/.pyenv/shims"),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
    "rbenv": {
        "home": "~/.rbenv",
        "trees": ("~/.rbenv/versions", "~/.rbenv/shims"),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
    "goenv": {
        "home": "~/.goenv",
        "trees": ("~/.goenv/versions", "~/.goenv/shims"),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
    "volta": {
        "home": "~/.volta",
        "trees": ("~/.volta/tools/image", "~/.volta/bin"),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
    "fnm": {
        "home": "~/Library/Application Support/fnm",
        "trees": ("~/Library/Application Support/fnm/node-versions", "~/.fnm/node-versions"),
        "beside": "",
        "beside_shims": (),
        "currency_recipes": {},
        "line_parts": 0,
        "mirror_variable": "",
    },
}


def under_home(path: str, home: str) -> str:
    """A `~`-relative table path under `home`, which tests point at a fixture tree."""
    return os.path.join(home, path[2:]) if path.startswith("~/") else path


def version_manager_for(path: str, home: str) -> Tuple[str, str]:
    """(manager, the version directory it keeps this file in) for a file, or ("", "").

    The real file decides, symlinks resolved: `~/bin/node` is nvm's because it resolves into
    `~/.nvm/versions/node`. Outside the home folder a manager is known by its own executable
    beside the file, which is where tfenv writes its `terraform` shim wherever it is installed,
    and only for a script carrying a shim name it writes: any other file in that directory is
    somebody's own. Apple's directories are never a manager's.
    """
    if not path:
        return "", ""
    real = os.path.realpath(path)
    directory = os.path.dirname(real)
    for manager, spec in VERSION_MANAGERS.items():
        for tree in spec["trees"]:
            root = os.path.realpath(under_home(tree, home))
            if real.startswith(root + os.sep):
                first = os.path.join(root, os.path.relpath(real, root).split(os.sep)[0])
                # A tree of files, a shim directory, is its own version directory.
                return manager, first if os.path.isdir(first) else root
        if (
            spec["beside"]
            and directory not in SYSTEM_BINARY_DIRS
            and os.path.basename(real) in spec["beside_shims"]
            and os.path.isfile(os.path.join(directory, spec["beside"]))
            and is_script(real)
        ):
            return manager, directory
    return "", ""


def is_script(path: str) -> bool:
    """Whether the file starts with `#!`, as every shim a version manager writes does."""
    try:
        with open(path, "rb") as handle:
            return handle.read(2) == b"#!"
    except OSError:
        return False


def take_manager_owner(
    entry: CliTool,
    lookup: Dict[str, Dict[str, List[Any]]],
    home: str,
    mirror: Optional[Callable[[], Tuple[str, str]]] = None,
) -> bool:
    """Whether a version manager keeps this copy; if so the tool records that manager as its
    owner, and no recipe installs over it.

    Its only recipe is the currency one the manager's table names, kept by identifier so a
    recipe for another release line or another installer is never the comparison. `mirror`
    answers (raw mirror, source) for a manager with a mirror variable, asked only then; the
    record keeps the redacted form and the source.
    """
    manager, version_dir = version_manager_for(entry["path"], home)
    if not manager:
        return False
    spec = VERSION_MANAGERS[manager]
    raw_mirror, mirror_source = mirror() if mirror and spec["mirror_variable"] else ("", "")
    entry["owner"] = manager
    entry["install_recipe"] = ""
    entry["installable_types"] = []
    entry["buildable_types"] = []
    entry["manager"] = {
        "home": under_home(spec["home"], home),
        "version_dir": version_dir,
        "links": manager_links(entry["path"], version_dir),
        "mirror": nvm_mirror.redact(raw_mirror),
        "mirror_source": mirror_source,
        "recipe_version": "",
        "mirror_note": "",
        "mirror_newer_line": "",
    }
    identifier = spec["currency_recipes"].get(entry["name"], "")
    options = lookup.get(normalize(entry["name"]), {}).get(CHECK_RECIPE_TYPE, [])
    # The first download option that is the named recipe, or None.
    vetted = next((option for option in options if option.get("identifier") == identifier), None)
    if identifier and vetted is not None:
        entry["recipe"] = str(vetted.get("shortname", ""))
        entry["recipe_types"] = [CHECK_RECIPE_TYPE]
        entry["recipe_available"] = bool(vetted.get("repo_configured"))
        entry["recipe_match"] = MATCH_MANAGER
    entry["recipe_note"] = "kept by {} in {}; no recipe installs over it{}".format(
        manager,
        version_dir,
        ", and {} states its release line's newest".format(identifier) if entry["recipe"] else "",
    )
    return True


def login_shell_mirror(runner: Runner = dtcommon.run) -> str:
    """NVM_NODEJS_ORG_MIRROR as the operator's login shell exports it, "" when unset or unread.

    Read by the PATH spawn when the inventory asked the shell; asked here, with the same argv,
    only when nothing in this process has, so the shell runs once whichever needs it first.
    """
    if _login_shell_mirror is None:
        shell_path_entries(runner)
    return _login_shell_mirror or ""


def configured_mirror(config: Dict[str, Any], runner: Runner = dtcommon.run) -> Tuple[str, str]:
    """(the mirror as a command names it, source): the `NvmNodejsOrgMirror` setting, else the
    login shell's export.

    The setting is the preference layer as `dtconfig.load_config` merged it, so a managed value
    outranks a user one as for every preference, and config.json below both. It holds no
    credential: with `NvmNodejsOrgMirrorCredential` on, the credential is in the keychain and
    the answer carries `nvm_mirror.CREDENTIAL_PLACEHOLDER` in its place. A setting that holds a
    credential itself is answered with the placeholder too, so the record redacts the same, and
    `mirror_for_record` refuses it. No keychain is read here.
    """
    autopkg = config.get("autopkg") or {}
    setting = str(autopkg.get("nvm_nodejs_org_mirror") or "").strip()
    if setting:
        bare, inline = nvm_mirror.split_credential(setting)
        stored = bool(autopkg.get("nvm_nodejs_org_mirror_credential"))
        placeholder = nvm_mirror.CREDENTIAL_PLACEHOLDER if stored or inline else ""
        return nvm_mirror.with_credential(bare, placeholder), nvm_mirror.SOURCE_PREFERENCE
    exported = login_shell_mirror(runner).strip()
    return (exported, nvm_mirror.SOURCE_LOGIN_SHELL) if exported else ("", "")


def plaintext_credential(config: Dict[str, Any]) -> bool:
    """Whether the `NvmNodejsOrgMirror` setting holds a credential of its own."""
    setting = str((config.get("autopkg") or {}).get("nvm_nodejs_org_mirror") or "").strip()
    return bool(nvm_mirror.split_credential(setting)[1])


def same_mirror(
    manager: Optional[Mapping[str, Any]], config: Dict[str, Any], runner: Runner
) -> Tuple[str, str]:
    """(the mirror as a command names it, source) when the record's source still names the
    mirror the record redacted, else ("", "")."""
    if not manager or not manager.get("mirror_source"):
        return "", ""
    named, source = configured_mirror(config, runner)
    if source != manager.get("mirror_source") or nvm_mirror.redact(named) != manager.get("mirror"):
        return "", ""
    return named, source


def mirror_for_record(
    manager: Optional[Mapping[str, Any]],
    config: Dict[str, Any],
    runner: Runner = dtcommon.run,
    credential: Optional[Callable[[], Tuple[str, str]]] = None,
) -> Tuple[str, str]:
    """(the raw mirror a tool's record names, read again from its source, "") or ("", why).

    The raw value is for fetching the index alone, never for a command or a file. Empty with a
    reason when the record names none, when its source now names another mirror - a different
    redacted form, so another host or path - than the one the figure was read from, when the
    setting holds a credential in plain text, and when the keychain's credential cannot be read:
    the index is then not read at all, because without its credential the mirror is not the one
    configured. A new token for the same mirror redacts the same and is used: the old one may be
    revoked. `credential` answers (credential, why); it defaults to the inventory helper's read.
    """
    if not manager or not manager.get("mirror_source"):
        return "", "the record names no mirror"
    named, source = same_mirror(manager, config, runner)
    if not source:
        return "", "the mirror changed between the inventory and its index read; re-check"
    if source != nvm_mirror.SOURCE_PREFERENCE:
        return named, ""
    if plaintext_credential(config):
        return "", nvm_mirror.PLAINTEXT_REFUSAL
    bare, placeholder = nvm_mirror.split_credential(named)
    if not placeholder:
        return bare, ""
    if credential is None:
        helper = munki_managed.resolve_inventory_helper(config)
        secret, why = nvm_mirror.read_keychain_credential(helper, runner)
    else:
        secret, why = credential()
    if why:
        return "", why
    return nvm_mirror.with_credential(bare, secret), ""


def command_mirror_for_record(
    manager: Optional[Mapping[str, Any]], config: Dict[str, Any], runner: Runner = dtcommon.run
) -> Optional[str]:
    """The `NVM_NODEJS_ORG_MIRROR` value a handed-over install sets: "" for none, None for no
    command at all.

    None when the record names a mirror its source no longer names, or a setting holding a
    credential in plain text, because an install without the mirror would download from
    nodejs.org. A setting's mirror carries `nvm_mirror.CREDENTIAL_PLACEHOLDER` for its
    credential, which the app fills when the command is copied. A login shell's mirror is ""
    (no prefix): the shell the command is pasted into is the one that exports it, so the command
    leans on that export and names no token at all.
    """
    if not manager or not manager.get("mirror_source"):
        return ""
    named, source = same_mirror(manager, config, runner)
    if not source:
        return None
    if source == nvm_mirror.SOURCE_LOGIN_SHELL:
        return ""
    if plaintext_credential(config):
        return None
    return named


def apply_mirror_index(
    tools: List[CliTool],
    config: Dict[str, Any],
    support_dir: str,
    fetcher: nvm_mirror.Runner = dtcommon.run,
    machine: str = "",
    shell_runner: Runner = dtcommon.run,
    credential: Optional[Callable[[], Tuple[str, str]]] = None,
) -> int:
    """Replace the recipe's figure with the mirror's for each manager tool whose record names a
    mirror and whose currency recipe is asked; return how many indexes were fetched.

    The installed line's newest on the mirror is the figure, because it is the one `nvm install`
    can fetch here; the recipe's stays as `recipe_version`, so a mirror behind nodejs.org is
    flagged. An unreadable mirror is `unknown` with the reason, never nodejs.org's figure. Each
    mirror is read once per run however many tools name it.
    """
    reads: Dict[str, nvm_mirror.IndexRead] = {}
    fetched = 0
    for tool in tools:
        manager = tool.get("manager")
        spec = VERSION_MANAGERS.get(str(tool.get("owner") or ""))
        if not manager or spec is None or tool["name"] not in spec["currency_recipes"]:
            continue
        if not manager["mirror_source"]:
            continue
        raw, why = mirror_for_record(manager, config, shell_runner, credential)
        manager["recipe_version"] = tool["upstream_version"]
        tool["upstream_source"] = nvm_mirror.UPSTREAM_SOURCE
        tool["upstream_version"] = ""
        tool["currency"] = CURRENCY_UNKNOWN
        if not raw:
            tool["upstream_unread"] = why
            continue
        if raw not in reads:
            reads[raw] = nvm_mirror.read_index(
                raw,
                support_dir,
                upstream_window_for(tool["name"]),
                config.get("retry", {}),
                fetcher,
                machine,
            )
            fetched += reads[raw]["served"] == "fetched"
        offer = reads[raw]
        if offer["error"]:
            tool["upstream_unread"] = "the mirror's index could not be read: " + offer["error"]
            continue
        parts = spec["line_parts"] or 1
        line = ".".join(version_shaped(tool["version"]).split(".")[:parts])
        newest_on_line = offer["newest_by_line"].get(line, "")
        if offer["newest"] and line and dtcommon.version_is_below(line, offer["newest"]):
            newer_line = ".".join(offer["newest"].split(".")[:parts])
            if newer_line != line:
                manager["mirror_newer_line"] = offer["newest"]
        if not newest_on_line:
            tool["upstream_unread"] = "the mirror's index lists no {}.x with {}".format(
                line or tool["version"], offer["tarball"]
            )
            continue
        tool["upstream_version"] = newest_on_line
        tool["upstream_unread"] = ""
        tool["currency"] = tool_currency(tool["version"], newest_on_line, tool)
        installed = version_shaped(tool["version"])
        if installed and dtcommon.version_is_below(newest_on_line, installed):
            manager["mirror_note"] = (
                "{} is newer than the newest {}.x the mirror's index lists, {}: the index's "
                "word, which a proxy may be caching or holding back for a cool-down".format(
                    installed, line, newest_on_line
                )
            )
    return fetched


def manager_links(path: str, version_dir: str) -> List[ManagerLink]:
    """The path as a link into `version_dir`, or [] if it is not one.

    The first hop's directory is resolved and its file name kept: `~/bin/npm` names
    `v26.13.1/bin/npm`, itself a link to `../lib/node_modules/npm/bin/npm-cli.js`, and the
    update re-points to the next version's `bin/npm`, not to where that resolves today.
    """
    if not os.path.islink(path):
        return []
    # A relative target resolves from the link's own directory, as the kernel resolves it.
    target = os.path.join(os.path.dirname(path), os.readlink(path))
    named = os.path.join(os.path.realpath(os.path.dirname(target)), os.path.basename(target))
    if not named.startswith(version_dir + os.sep):
        return []
    return [{"link": path, "within": os.path.relpath(named, version_dir)}]


def inventory(
    config: Dict[str, Any],
    lookup: Optional[Dict[str, Dict[str, List[Any]]]] = None,
    managed: Optional[munki_managed.ManagedIndex] = None,
    app_owners: Optional[Dict[str, str]] = None,
    receipt_families: Optional[Dict[str, ReceiptFamily]] = None,
    index: Optional[Dict[str, Any]] = None,
    repo_root: str = "",
) -> List[CliTool]:
    """One entry per tracked tool, resolved in the order the operator's shell resolves them.

    The order is asked of the shell, not assumed. `SEARCH_PATH_DEFAULT` is the fallback and is
    explicitly *not* a description of anybody's PATH: it had `~/bin` first, where this machine
    really has it 18th, which made every statement about which of two copies runs wrong in the
    same direction.

    `app_owners` is {real bundle path: recipe-map state} for the apps somebody other than
    autopkg keeps current, and `receipt_families` is {package id: the recipe family a recipe
    naming that package reaches}; both are light 3's, built before this runs. `index` and
    `repo_root` are the search index and the recipe checkouts `refuse_app_recipes` reads chains
    from; without them no match is refused.
    """
    autopkg_config = config.get("autopkg", {})
    tracked = list(autopkg_config.get("cli_tools", TRACKED_DEFAULT))
    configured = autopkg_config.get("cli_search_path", None)
    discover = bool(autopkg_config.get("cli_discovery", True))
    # The configured list is the operator's own setting rather than their shell's, so its
    # repeats are not a finding about their dotfiles.
    duplicates: List[PathDuplicate] = []
    if configured:
        # A list comprehension trimming each entry, as shell_search_path does its own.
        search_path = [
            without_trailing_separator(os.path.expanduser(entry)) for entry in configured
        ]
    else:
        entries, path_error = shell_path_entries()
        duplicates = duplicated_entries(entries)
        search_path = first_occurrences(entries)
        if path_error or not search_path:
            dtcommon.log(
                "cli tools: {}; falling back to the built-in order, which is a guess".format(
                    path_error or "shell PATH empty"
                )
            )
            search_path = [os.path.expanduser(entry) for entry in SEARCH_PATH_DEFAULT]
    global _resolved_search_path, _search_path_duplicates, _orphans
    _resolved_search_path = list(search_path)
    _search_path_duplicates = duplicates
    # Walked before discovery, so a launcher whose target is gone never becomes a tool: it has
    # no version to read and no recipe to be matched to, and asking upstream about it reported
    # a check failure for software that is not on this Mac.
    _orphans, unread_launchers = orphans_on(search_path)
    orphan_paths = {orphan["path"] for orphan in _orphans}
    if _orphans or unread_launchers:
        dtcommon.log(
            "cli tools: {} on the search path{}".format(
                dtcommon.counted(len(_orphans), "orphaned launcher"),
                "; {} could not be read: {}".format(
                    len(unread_launchers), ", ".join(unread_launchers)
                )
                if unread_launchers
                else "",
            )
        )
    if discover:
        # The configured list is a floor, never a ceiling. A hardcoded set answers "is this
        # tool current" only for tools somebody thought to name, which is the wrong shape for
        # the question being asked: the tools worth knowing about are the ones on the path, and
        # nobody maintains a list of those by hand. `coderabbit` had an `.install` recipe and
        # was invisible purely because it was not in the tuple.
        # Named separately from discovered, because only one of the two may be executed.
        named = set(tracked)
        tracked = sorted(named | set(executables_on(search_path)))
    else:
        named = set(tracked)
    found: List[CliTool] = []
    home = os.path.expanduser("~")
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    receipt_reader, save_receipt_answers, receipt_package = cached_receipt_reader(support_dir)

    def safe_reader(target: str) -> Tuple[str, str, str]:
        return buildinfo_only(target, receipt_reader)

    def named_reader(target: str) -> Tuple[str, str, str]:
        # Through the same cached receipt reader, so a named tool's receipt is remembered with
        # its package id like a discovered one's and `refuse_foreign_receipts` can test it.
        return read_version(target, receipt_reader)

    remembered_mirror: List[Tuple[str, str]] = []

    def mirror() -> Tuple[str, str]:
        # Asked at most once, and only for a manager that has a mirror variable.
        if not remembered_mirror:
            remembered_mirror.append(configured_mirror(config))
        return remembered_mirror[0]

    # A set comprehension over the launcher directories, expanded once for the loop below.
    launcher_dirs = {os.path.expanduser(directory) for directory in MANAGER_LAUNCHER_DIRS}
    skipped_launchers: List[str] = []
    # A dict comprehension resolving every tracked name once, so the munki package pass below
    # can be asked about every real file in one sweep before any tool is matched to a recipe.
    resolved = {name: resolve_on_path(name, search_path) for name in tracked}
    munki_packages = munki_package_owners(
        {os.path.realpath(path) for path in resolved.values() if path}, managed, support_dir
    )
    for name in tracked:
        path = resolved[name]
        if not path or path in orphan_paths:
            continue
        # Only discovered ones: a tool the operator named is theirs to have tracked.
        if name not in named and os.path.dirname(path) in launcher_dirs:
            skipped_launchers.append(name)
            continue
        # Configured tools may be executed for a version flag; discovered ones may not. The
        # operator naming a tool is what opts into running it, and `binary_version.read_version`
        # says so in its own docstring: enumerating callers want build info alone. Sweeping the
        # path and running `--version` on everything would have executed `/usr/local/munki`'s
        # `preflight`, `postflight` and `removepackages`, which do real work when invoked.
        reader = named_reader if name in named else safe_reader
        version, source, module = reader(path)
        bundled_at = os_bundled_copy(name, path)
        entry: CliTool = {
            "name": name,
            "path": path,
            "version": version,
            "version_source": source,
            "module": module,
            "recipe": "",
            "install_recipe": "",
            "recipe_types": [],
            "self_update": SELF_UPDATE_COMMANDS.get(name, ""),
            # Filled in below, in one batch: see `signing_for`.
            "signing": "",
            "path_precedence": next(
                (
                    position
                    for position, directory in enumerate(search_path)
                    if os.path.dirname(path) == directory
                ),
                -1,
            ),
            "aliases": [],
            # A list comprehension leaving out the orphaned launchers, which are no copy.
            "other_copies": [
                copy
                for copy in other_copies_on_path(name, path, search_path, reader)
                if copy["path"] not in orphan_paths
            ],
            "os_bundled_at": bundled_at,
            # Executes the OS copy to read its version, which is the daemon's privilege rather
            # than a table's: decision 7. Only for a tool the operator named, as for the copy that
            # wins: Apple's copy is another program with the same name, and running it for a
            # discovered tool ran `/usr/bin/ssh version`, which connects to a host named
            # `version`, beside Homebrew's openssh. Never the developer-tool shim, which opens the
            # Command Line Tools installer on a Mac without them. Through `dtcommon.run`, so it
            # runs in a session of its own, recorded, and a timeout or a stop reaches its group.
            "os_bundled_version": (
                binary_version.version_from_flag(bundled_at, dtcommon.run)
                if bundled_at and name in named and not developer_shim(bundled_at)
                else ""
            ),
            "installable_types": [],
            "buildable_types": [],
            "recipe_available": False,
            "recipe_note": "",
            "upstream_version": "",
            "currency": "",
            "upstream_refused": "",
            "upstream_carried_from_utc": "",
            "receipt_refused": "",
            "receipt_package": "",
            "download_identifier": "",
            "upstream_source": "",
            "upstream_unread": "",
            "upstream_memo_utc": "",
            "owner": "",
            "recipe_match": "",
            "manager": None,
            "architectures": [],
        }
        # Software munki enforces is munki's job, exactly as for app bundles. Without this a
        # munki-managed tool reads as our problem - `santactl` was reported behind upstream
        # while `santa` sits in munki's ManagedInstalls, which is the same class of error as
        # reporting Falcon as needing a recipe.
        # Checked against the *product* name as well as the executable, because munki enforces
        # products: the item is `santa` while the executable is `santactl`, and `RECIPE_ALIASES`
        # already has that mapping. The realpath matters too - most of these are symlinks
        # into an app bundle, and the bundle path is what munki's catalog records - so the real
        # file's enclosing `.app` is asked as well as the file. A payload pkg declares no path at
        # all, and the package that laid the real file down is then the only link: `turbo` is
        # `com.<vendor>.turbo`'s, which `<vendor>_turbo` enforces from `/opt/<vendor>/lib`.
        candidates = [name, RECIPE_ALIASES.get(name, ""), MUNKI_ITEM_ALIASES.get(name, "")]
        real_path = os.path.realpath(path)
        munki_package = munki_packages.get(real_path, "")
        # A generator over each candidate name against the real file and its bundle.
        if managed is not None and (
            munki_package
            or any(
                munki_managed.is_managed(managed, candidate, where)
                for candidate in candidates
                if candidate
                for where in (real_path, enclosing_bundle_path(path))
                if where
            )
        ):
            entry["recipe_note"] = "managed by munki{}; currency is munki's job".format(
                " (installed by {}, a package it enforces)".format(munki_package)
                if munki_package
                else ""
            )
            entry["owner"] = OWNER_MUNKI
            found.append(entry)
            continue
        # The manager first: its tree is in the home folder, so no app bundle contains it.
        if not take_manager_owner(entry, lookup or {}, home, mirror) and not take_app_owner(
            entry, app_owners or {}
        ):
            if munki_managed.ownership_unknown(managed):
                # munki manages items here and a catalog did not read, so this tool may be
                # one it enforces: a recipe would hand over `autopkg make-override` and fail
                # light 3 over the IT team's software. No recipe, and the row says why.
                entry["recipe_note"] = munki_managed.unread_note(managed)
            else:
                annotate_recipe(entry, lookup or {})
        # A copy a manager keeps is the manager's to remove, so the duplicate rows say whose.
        for copy in entry["other_copies"]:
            copy_owner, _ = version_manager_for(copy["path"], home)
            if copy_owner:
                copy["owner"] = copy_owner
        found.append(entry)
    if skipped_launchers:
        dtcommon.log(
            "cli tools: {} a manager owns, not inventoried: {}".format(
                dtcommon.counted(len(skipped_launchers), "launcher"),
                ", ".join(sorted(skipped_launchers)),
            )
        )
    save_receipt_answers()
    found = collapse_aliases(found)
    signatures, identifiers = signing_for(
        [entry["path"] for entry in found if entry["path"]], config
    )
    for entry in found:
        entry["signing"] = signatures.get(entry["path"], SIGNING_UNSIGNED)
    refuse_foreign_receipts(found, receipt_package, identifiers, named)
    adopt_receipt_builds(found, receipt_reader, receipt_package, identifiers)
    for entry in found:
        if entry["version_source"] == binary_version.SOURCE_RECEIPT:
            entry["receipt_package"] = receipt_package(entry["path"])
    resolve_unknown_versions(found, config, identifiers)
    prefer_receipt_families(found, receipt_families or {})
    # After the receipts and signatures are read, because they are what tells a tool from an app.
    refuse_app_recipes(found, lookup or {}, index or {}, repo_root, identifiers)
    return found


def munki_package_owners(
    real_paths: Set[str], managed: Optional[munki_managed.ManagedIndex], support_dir: str
) -> Dict[str, str]:
    """{real path: package id} for files a package munki enforces installed; {} when unknown.

    Measured 2026-12-08: 30 `pkgutil --files` and 1.2s per run here, for four tools (`turbo`,
    `dialog`, `osqueryctl`, `osqueryd`), so the answer is kept in `MUNKI_PACKAGE_CACHE_FILENAME`
    while the receipts token and munki's enforced package ids are unchanged, empty answers
    included. A file rewritten in place keeps its answer: the path is still the enforced
    package's, and munki reinstalls that package over whatever replaced it. `support_dir` empty
    disables the cache, which is what the tests use.
    """
    if managed is None or not real_paths:
        return {}
    token = receipts_token()
    package_ids = sorted(managed["receipt_ids"])
    cache_path = os.path.join(support_dir, MUNKI_PACKAGE_CACHE_FILENAME) if support_dir else ""
    held: Dict[str, str] = {}
    if cache_path:
        try:
            with open(cache_path) as handle:
                stored = json.load(handle)
            if (
                isinstance(stored, dict)
                and stored.get("receipts_token") == token
                and stored.get("package_ids") == package_ids
            ):
                held = {
                    str(real): str(owner) for real, owner in (stored.get("owners") or {}).items()
                }
        except (OSError, ValueError, AttributeError):
            held = {}
    missing = real_paths - set(held)
    if missing:
        found = munki_managed.files_from_enforced_packages(managed, missing, dtcommon.run)
        if found is None:
            # Unknown is not "munki installed none of these", so nothing is cached for it.
            return {real: owner for real, owner in held.items() if real in real_paths and owner}
        # A dict comprehension answering every missing path, "" where no enforced package does.
        if not managed["receipt_ids_read"]:
            # A catalog did not read: an owner found among the ids that did read is an owner,
            # but no match is not "nobody's", so nothing is cached and no "" is kept.
            held.update(found)
            return {real: owner for real, owner in held.items() if real in real_paths and owner}
        held.update({real: found.get(real, "") for real in missing})
        if cache_path:
            write_error = artifacts.write_json_atomically(
                cache_path, {"receipts_token": token, "package_ids": package_ids, "owners": held}
            )
            if write_error:
                dtcommon.log("cli tools: munki package cache not written: " + write_error)
    # A dict comprehension keeping only the asked paths an enforced package claims.
    return {real: owner for real, owner in held.items() if real in real_paths and owner}


def no_receipt(path: str) -> str:
    """A receipt reader that answers nothing, for a file whose receipt was already refused."""
    del path
    return ""


def refuse_foreign_receipts(
    tools: List[CliTool],
    receipt_package: Callable[[str], str],
    identifiers: Dict[str, str],
    named: Set[str],
) -> None:
    """Drop a `pkgutil --file-info` version that is another package's, and read on past it.

    A refused tool is read again with no receipt source: a named one may reach its version flag,
    as it would have with no receipt at all; a discovered one reaches only the path token, and
    `resolve_unknown_versions` may still try a flag for it under the same opt-in as any other.
    """
    for tool in tools:
        if tool["version_source"] != binary_version.SOURCE_RECEIPT:
            continue
        refusal = receipt_refusal(
            tool["version"], receipt_package(tool["path"]), identifiers.get(tool["path"], "")
        )
        if not refusal:
            continue
        tool["receipt_refused"] = refusal
        if tool["name"] in named:
            version, source, module = read_version(tool["path"], no_receipt)
        else:
            version, source, module = buildinfo_only(tool["path"], no_receipt)
        tool["version"] = version
        tool["version_source"] = source
        tool["module"] = module
        dtcommon.log("cli tools: {}: {}".format(tool["name"], refusal))


def adopt_receipt_builds(
    tools: List[CliTool],
    receipt_reader: Callable[[str], str],
    receipt_package: Callable[[str], str],
    identifiers: Dict[str, str],
) -> None:
    """Take the receipt's version for a bundle-read tool when it is the bundle's plus a build.

    MacAdmins Python's bundle says `3.15.1` and its package, `io.macadmins.python.recommended`,
    says `3.15.1.80795`, the Python release and MacAdmins' build number. The recipe offers the
    package's figure, so the bundle's compared as behind a release it is. The receipt is taken
    only when it repeats every component the bundle gave and adds more, so it can only make the
    same release more precise: `1.2` against an upstream `1.2.1` still reads as behind whenever no
    receipt says `1.2.<n>`. `receipt_for` has already refused a receipt older than the file, and
    `receipt_refusal` one that is another package's.
    """
    for tool in tools:
        if tool["version_source"] != binary_version.SOURCE_BUNDLE or not tool["version"]:
            continue
        version = receipt_reader(tool["path"])
        if not version.startswith(tool["version"] + "."):
            continue
        package_id = receipt_package(tool["path"])
        if receipt_refusal(version, package_id, identifiers.get(tool["path"], "")):
            continue
        tool["version"] = version
        tool["version_source"] = binary_version.SOURCE_RECEIPT


# Package id components that name a vendor, a packaging convention or a role, never a product.
# pkg_receipts' name match skips them, and `receipt_refusal` reads them as naming nobody.
GENERIC_ID_PARTS = {
    "com",
    "org",
    "io",
    "net",
    "tech",
    "de",
    "au",
    "us",
    "ai",
    "pkg",
    "app",
    "apps",
    "mac",
    "macos",
    "osx",
    "cli",
    "agent",
    "installer",
    "core",
    "recommended",
    "signed",
    "plist",
}
# Labels a signing identifier or a package id share without naming the same publisher or product:
# the reverse-DNS top level, packaging words, and code hosts whose namespace contains many authors.
# `com.github.foo` and `com.github.autopkg.bar` share `github` and nothing else.
IDENTIFIER_SHARED_LABELS = {"github", "gitlab", "googlecode", "sourceforge", "bitbucket"}


def receipt_refusal(version: str, package_id: str, signing_identifier: str) -> str:
    """Why a receipt's version is not this binary's, or "" when nothing says it is not.

    A receipt names the package that laid a file down, and a package can be somebody's bundle of
    other people's tools: `/usr/local/bin/desktoppr` here belongs to an internal bootstrap
    package, version 7.4.1, while desktoppr itself is 0.5 - and the receipt's figure compared as
    newer than upstream and listed the tool as current. The binary's own signing identifier is
    the publisher's word for what it is, so a reverse-DNS identifier sharing no label with the
    package id says the package is not the tool's.

    Only that contradiction refuses. A bare identifier (`rg`, `iconimporter`), a linker default
    (`a.out`), a hash (`dff708-aws`) or no signature at all says nothing about the package, and
    those are most of the receipts here - munki's own tools are signed by bare name and are
    munki's packages. Measured on 2026-12-01, 23 tools here took a receipt version and this
    refuses one, desktoppr. Requiring a match instead would also drop the 20 whose identifier is
    not reverse-DNS, and requiring the tool's name in the package id would drop 12 true ones:
    munki's admin tools in `com.googlecode.munki.admin` and git's helpers in `apple-git`.
    """
    # Lower-cased, punctuation dropped, so `git-lfs` and `gitlfs` meet.
    identifier_labels = [normalize(label) for label in signing_identifier.split(".")]
    if not package_id or len(identifier_labels) < 2:
        return ""
    if identifier_labels[0] not in GENERIC_ID_PARTS:
        return ""  # not reverse-DNS: `a.out` has a dot and no publisher
    ignored = GENERIC_ID_PARTS | IDENTIFIER_SHARED_LABELS
    # Set comprehensions over each side's labels, minus the ones that name nobody in particular.
    ours = {label for label in identifier_labels if label and label not in ignored}
    theirs = {normalize(label) for label in package_id.split(".")} - ignored - {""}
    if any(names_agree(label, other) for label in ours for other in theirs):
        return ""
    return "pkg receipt {} {} is not this tool's package: the binary is signed as {}".format(
        package_id, version, signing_identifier
    )


# Signing values that are not a Developer ID Team ID. Anything else is a ten-character team
# somebody can be held to, which is the whole basis for the opt-in below.
UNATTRIBUTED_SIGNING = ("", "adhoc", "unsigned")


def resolve_unknown_versions(
    tools: List[CliTool], config: Dict[str, Any], identifiers: Optional[Dict[str, str]] = None
) -> None:
    """Two more sources for the tools nothing has answered for yet, in increasing cost.

    Measured before either was built, because the obvious lever was the weak one. Of 34 tools
    with no version here, the receipt sweep answers 3 and reading a version flag answers 23 -
    but only 12 tools in the whole inventory have an upstream figure to compare against, so a
    version is worth having and is not by itself a finding.

    **Receipts first**, because they execute nothing: one sweep for every unknown at once,
    cached until a package is installed. **The version flag second and only on request**, since
    running a discovered binary is a boundary the operator has to move deliberately - and then
    only for one signed by a Team ID. Adhoc and unsigned stay unread: the argument for running
    something is that somebody can be held to it, and those are exactly the builds where nobody
    can. `bazel` here is adhoc and stays unknown, deliberately.

    A swept receipt is held to the same test as a `--file-info` one, `receipt_refusal`, against
    `identifiers`: {path: signing identifier}, from the same pass that read the Team IDs.

    A placeholder is asked about too. Go build info answers first and is current by
    construction, so a binary built from an untagged tree reports `(devel)` and the receipt is
    never reached: `packer` here is `(devel)` while `com.hashicorp.Packer` says 1.15.0 for that
    same file, unwritten since the install. The sweep's mtime guard is what makes the receipt
    fit to stand in, and a receipt that is itself no release keeps the placeholder.
    """
    # A list comprehension: tools with a path and no version a comparison can order.
    unknown = [
        tool
        for tool in tools
        if tool["path"]
        and (not tool["version"] or not binary_version.release_shaped(tool["version"]))
    ]
    if not unknown:
        return
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    from_receipts = receipt_versions([tool["path"] for tool in unknown], support_dir)
    for tool in unknown:
        version, package_id = from_receipts.get(tool["path"], ("", ""))
        if not binary_version.release_shaped(version):
            continue
        refusal = receipt_refusal(version, package_id, (identifiers or {}).get(tool["path"], ""))
        if refusal:
            tool["receipt_refused"] = refusal
            dtcommon.log("cli tools: {}: {}".format(tool["name"], refusal))
            continue
        tool["version"] = version
        tool["version_source"] = binary_version.SOURCE_RECEIPT_BOM
        tool["receipt_package"] = package_id
    if not config.get("autopkg", {}).get("cli_execute_version_flag", False):
        return
    still_unknown = [
        tool
        for tool in unknown
        if not tool["version"] and str(tool.get("signing", "")) not in UNATTRIBUTED_SIGNING
    ]
    for tool in still_unknown:
        version, source, module = read_version(tool["path"])
        if not version:
            continue
        tool["version"] = version
        tool["version_source"] = source
        tool["module"] = module
    if still_unknown:
        dtcommon.log(
            "cli tools: version flag run for {}, {} answered".format(
                dtcommon.counted(len(still_unknown), "signed tool"),
                sum(1 for tool in still_unknown if tool["version"]),
            )
        )


def prefer_receipt_families(tools: List[CliTool], families: Dict[str, ReceiptFamily]) -> None:
    """A recipe family reached from a recipe naming the tool's receipt package wins over a name.

    The receipt is what installed this file, and a recipe that names its package id is about
    this file. A family with no `.download` leaves the tool with no figure to compare against
    rather than falling back to the name's recipe, which would be measuring another product.
    A tool whose app has another owner keeps that owner; a refused receipt names nothing.
    """
    for tool in tools:
        family = families.get(tool["receipt_package"]) if tool["receipt_package"] else None
        # A tool whose recipe was withheld because munki may enforce it stays without one: its
        # package is exactly what the unread catalog would have named.
        if family is None or tool["owner"] or munki_managed.withheld_for_munki(tool["recipe_note"]):
            continue
        # The note stays apply_recipe_types' own: the repo-add row parses a leading
        # `repo not added:` out of it, and `recipe_match` already says how this one was reached.
        apply_recipe_types(tool, family["types"], family["key"], MATCH_RECEIPT_PACKAGE)
        if CHECK_RECIPE_TYPE not in family["types"]:
            tool["recipe"] = ""
            tool["recipe_available"] = False
            tool["currency"] = CURRENCY_UNKNOWN
            tool["upstream_unread"] = "its recipe family has no download that states a version"
        refuse_another_apps_recipe(tool)


def collapse_aliases(tools: List[CliTool]) -> List[CliTool]:
    """One row per file, however many names reach it.

    `~/bin/cr` is a symlink to `/usr/local/bin/coderabbit`. Inventoried by name they are two
    tools, so one outdated binary produced two findings, two commands and two rows saying the
    same thing about the same file - and the second row named a path that removing would only
    break the alias.

    The survivor is the name the file actually has, because that is what a recipe and a receipt
    know it by; the others are recorded as aliases and mentioned in the row. Ordering is by
    where each was found on the search path, so the survivor is also the copy the shell
    resolves when both names are typed.

    Not the same question as `other_copies`, which is several *files* sharing a name. This is
    several names sharing a file, and conflating the two reported an alias as a duplicate
    install somebody could delete.
    """
    by_real: Dict[str, List[CliTool]] = {}
    for tool in tools:
        if not tool["path"]:
            continue
        by_real.setdefault(os.path.realpath(tool["path"]), []).append(tool)
    kept: List[CliTool] = []
    for real, group in by_real.items():
        if len(group) == 1:
            kept.append(group[0])
            continue
        # The entry whose own path *is* the file, else the one the shell finds first.
        survivor = next(
            (tool for tool in group if os.path.realpath(tool["path"]) == tool["path"]),
            min(group, key=lambda tool: tool["path_precedence"]),
        )
        survivor["aliases"] = sorted(
            tool["name"] for tool in group if tool["name"] != survivor["name"]
        )
        # One file, so one manager: every name's link is re-pointed when the version moves.
        manager = survivor["manager"]
        if manager is not None:
            # A list comprehension over every link the group's names recorded.
            manager["links"] = [
                link for tool in group if tool["manager"] for link in tool["manager"]["links"]
            ]
        # The file's own name often matches no recipe where a link to it does: `examplectl`
        # matches, `examplectl-1.3.2` does not. The match is about the file, so it moves over.
        # Not onto a survivor whose recipe was withheld over munki: the alias's recipe is about
        # the same file, which munki may enforce.
        if not survivor["recipe"] and not munki_managed.withheld_for_munki(survivor["recipe_note"]):
            matched = [tool for tool in group if tool["recipe"]]
            if matched:
                carry_recipe(min(matched, key=lambda tool: tool["path_precedence"]), survivor)
        del real
        kept.append(survivor)
    return sorted(kept, key=lambda tool: tool["name"])


def carry_recipe(source: CliTool, target: CliTool) -> None:
    """Copy annotate_recipe's fields from one name for a file to another."""
    target["recipe"] = source["recipe"]
    target["install_recipe"] = source["install_recipe"]
    target["recipe_types"] = list(source["recipe_types"])
    target["installable_types"] = list(source["installable_types"])
    target["buildable_types"] = list(source["buildable_types"])
    target["recipe_available"] = source["recipe_available"]
    target["recipe_note"] = source["recipe_note"]
    # How it was reached travels with it: refuse_app_recipes asks only name and alias matches.
    target["recipe_match"] = source["recipe_match"]


# What an orphan is. A symlink whose chain does not resolve - `[ ! -e ]`, which follows every
# hop - and a wrapper script whose one invocation names an absolute path that is not there:
# `/usr/local/bin/tailscale` is `/Applications/Tailscale.app/Contents/MacOS/tailscale "$@"`,
# left behind when the app was deleted. ORPHAN_UNREAD is neither: a file that could not be
# read, or a chain that could not be followed, which says nothing about whether it is one.
ORPHAN_DANGLING_LINK = "dangling-symlink"
ORPHAN_MISSING_TARGET = "wrapper-target-missing"
ORPHAN_UNREAD = "unread"
# A wrapper is tiny, and nothing larger is read: a launcher is a line, and the bound keeps a
# directory walk from reading a 300 MB binary to learn it is not a script.
WRAPPER_READ_LIMIT = 4 * 1024
WRAPPER_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")
# Anything that makes the body more than one plain invocation: a sequence, a pipe, a
# substitution. Its target is then not one path, and the script is not called an orphan.
WRAPPER_CONTROL = re.compile(r"[;&|`<>]|\$\(")
# The errors that mean a path is absent, rather than that it could not be looked at.
ABSENT_ERRNOS = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)


def orphans_on(search_path: List[str]) -> Tuple[List[Orphan], List[str]]:
    """(every orphaned launcher on `search_path`, the paths that could not be read).

    The directories `executables_on` walks, and the manager's launcher directories left out
    too, since a Toolbox script pointing at an IDE it removed is Toolbox's to rewrite.
    """
    launcher_dirs = {os.path.expanduser(directory) for directory in MANAGER_LAUNCHER_DIRS}
    orphans: List[Orphan] = []
    unread: List[str] = []
    for directory in search_path:
        if (
            directory in SYSTEM_BINARY_DIRS
            or directory in launcher_dirs
            or any(marker in directory for marker in EXCLUDED_PATH_MARKERS)
        ):
            continue
        try:
            entries = sorted(os.listdir(directory))
        except OSError:
            continue
        for entry in entries:
            path = os.path.join(directory, entry)
            kind, target = orphan_verdict(path)
            if kind == ORPHAN_UNREAD:
                unread.append(path)
            elif kind:
                orphans.append({"path": path, "kind": kind, "target": target})
    return orphans, unread


def orphan_verdict(path: str) -> Tuple[str, str]:
    """(ORPHAN_* or "" for a launcher that works or is no launcher, the missing target)."""
    if os.path.islink(path):
        absent = path_absent(path)
        if absent is None:
            return ORPHAN_UNREAD, ""
        return (ORPHAN_DANGLING_LINK, os.readlink(path)) if absent else ("", "")
    if not os.access(path, os.X_OK):
        return "", ""  # not something the shell would run, so no launcher
    target, readable = wrapper_target(path)
    if not readable:
        return ORPHAN_UNREAD, ""
    if not target:
        return "", ""
    absent = path_absent(target)
    if absent is None:
        return ORPHAN_UNREAD, ""
    return (ORPHAN_MISSING_TARGET, target) if absent else ("", "")


def path_absent(path: str) -> Optional[bool]:
    """True when following `path` reaches nothing, False when it reaches a file, None when the
    lookup itself failed - a directory that would not be searched is not an absent target."""
    try:
        os.stat(path)
    except OSError as stat_error:
        return True if stat_error.errno in ABSENT_ERRNOS else None
    return False


def wrapper_target(path: str) -> Tuple[str, bool]:
    """(the absolute path a tiny shell wrapper hands its arguments to, or "", whether it read).

    A wrapper is a shell shebang and one invocation - `exec` optional - of an absolute path.
    Anything else, a larger file or a body that does two things, is no wrapper and answers "".
    """
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > WRAPPER_READ_LIMIT:
            return "", True
        with open(path, "rb") as handle:
            content = handle.read(WRAPPER_READ_LIMIT)
    except OSError:
        return "", False
    if not content.startswith(b"#!"):
        return "", True
    try:
        lines = content.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return "", True
    interpreter = lines[0][2:].split()
    if interpreter and os.path.basename(interpreter[0]) == "env":
        interpreter = interpreter[1:]
    if not interpreter or os.path.basename(interpreter[0]) not in WRAPPER_SHELLS:
        return "", True
    # A list comprehension over the body: every line that is neither blank nor a comment.
    body = [line.strip() for line in lines[1:] if line.strip() and not line.strip().startswith("#")]
    if len(body) != 1 or WRAPPER_CONTROL.search(body[0]):
        return "", True
    try:
        words = shlex.split(body[0])
    except ValueError:
        return "", True
    if words and words[0] == "exec":
        words = words[1:]
    if not words or not os.path.isabs(words[0]) or "$" in words[0]:
        return "", True
    return words[0], True


# How many symlink or wrapper hops `runs_through` follows before it stops looking.
RUNS_THROUGH_HOPS = 8


def runs_through(path: str) -> Set[str]:
    """Every path the shell passes through to run `path`: itself, each symlink hop, each tiny
    wrapper's `exec` target (read, never run), and the real file of each.

    A copy in this set is the live one whatever its version says: `/usr/local/bin/git` is
    `exec /opt/apple-git/bin/git "$@"`, so `/opt/apple-git/bin/git` is what runs, and deleting
    it as a superseded copy deletes git.
    """
    seen: Set[str] = set()
    current = path
    for _ in range(RUNS_THROUGH_HOPS):
        if not current or current in seen:
            break
        seen.update((current, os.path.realpath(current)))
        if os.path.islink(current):
            current = os.path.join(os.path.dirname(current), os.readlink(current))
            current = os.path.normpath(current)
            continue
        target, _ = wrapper_target(current)
        current = target
    return seen


def executables_on(search_path: List[str]) -> List[str]:
    """Every executable file reachable on `search_path`, by name.

    Apple's own directories are excluded for the reason decision 24 gives: the sealed system
    volume is not this tool's business, and including `/usr/bin` alone would add roughly a
    thousand names nothing here can act on. Cryptex and Apple-internal paths go with them.

    Names only, and no file is opened. Whether a name is a real product, a shim, a suite
    component or a version manager is decided later against the recipe index - doing it here
    would put product judgment inside a directory listing.
    """
    names: Set[str] = set()
    for directory in search_path:
        if directory in SYSTEM_BINARY_DIRS or any(
            marker in directory for marker in EXCLUDED_PATH_MARKERS
        ):
            continue
        try:
            entries = os.listdir(directory)
        except OSError:
            continue  # absent or unreadable; a missing path entry is its own finding elsewhere
        for entry in entries:
            full = os.path.join(directory, entry)
            if os.path.isfile(full) and os.access(full, os.X_OK):
                names.add(entry)
    return sorted(names)


def resolve_on_path(name: str, search_path: List[str]) -> str:
    """First match in the configured order, so an earlier directory shadows a later one."""
    resolved = shutil.which(name, path=os.pathsep.join(search_path))
    return resolved or ""


def other_copies_on_path(
    name: str,
    resolved: str,
    search_path: List[str],
    reader: Callable[[str], Tuple[str, str, str]],
) -> List[Dict[str, str]]:
    """Every other copy of `name` along the order, nearest first, with its version.

    The inventory stops at the first match because that is what runs. Stopping the *report*
    there hides something worth knowing, and an install is what creates it: putting ripgrep
    15.2.0 into /usr/local/bin left 15.1.0 sitting in ~/bin, invisible to a tool that only ever
    looked at the winner.

    `reader` decides whether these copies may be executed and has no default, because the
    default is what went wrong: this executed every copy regardless of how its tool was found.
    The execution boundary is per *tool*, not per file - an operator naming a tool is what opts
    into running it, and a copy further down the path does not change who chose it - so the
    caller passes the same reader it used for the winner. Reading a version flag off whatever
    shared a name with a discovered binary reached `/usr/bin/ruby`, `/usr/bin/gem` and
    `/usr/local/MacGPG2/bin/gpg` here, which is the sweep the discovery path exists to avoid.
    """
    found: List[Dict[str, str]] = []
    for directory in search_path:
        candidate = os.path.join(directory, name)
        if candidate == resolved or not os.access(candidate, os.X_OK):
            continue
        if os.path.isdir(candidate):
            continue
        version, _, _ = reader(candidate)
        found.append({"path": candidate, "version": version})
    return found


def read_version(
    path: str, receipt_reader: Optional[Callable[[str], str]] = None
) -> Tuple[str, str, str]:
    """(version, how it was read, Go module path). Build info first: it runs nothing.

    dtcommon.run is handed over so the execution fallback keeps this daemon's logging and timeout
    behavior; binary_version itself stays dependency-free for the extensions' sake.
    `receipt_reader` replaces the receipt source: the inventory's cached one, or `no_receipt`.

    Apple's developer-tool shim is read without executing, named or not, since running it opens
    the Command Line Tools installer on a Mac without them. Every version flag this module and
    the re-check run goes through here, so that holds for a named tool, another copy of one, and
    a discovered one under `AutopkgCliExecuteVersionFlag` whose link leads to the shim.
    """
    if developer_shim(path):
        return buildinfo_only(path, receipt_reader)
    return binary_version.read_version(path, dtcommon.run, receipt_reader)


def developer_shim(path: str, runner: Runner = dtcommon.run) -> bool:
    """Whether `path` resolves to Apple's developer-tool shim (`XCODE_TOOL_SHIM_IDENTIFIER`).

    Asked of `codesign` only for a file that really lives in a system directory, so a tool
    anywhere else costs no subprocess.
    """
    if os.path.dirname(os.path.realpath(path)) not in SYSTEM_BINARY_DIRS:
        return False
    _, identifier = read_signing_identity(path, runner)
    return identifier == XCODE_TOOL_SHIM_IDENTIFIER


def buildinfo_only(
    path: str, receipt_reader: Optional[Callable[[str], str]] = None
) -> Tuple[str, str, str]:
    """(version, how it was read, Go module path), never executing `path`.

    What a discovered tool gets. Four sources sit on the safe side of the execution boundary -
    Go build info, the pkg receipt that installed the file, the enclosing app bundle, and a
    version token in the path - so most tools answer without being run. The name is kept
    because callers read it as "the safe one"; `binary_version` owns the ordering.
    """
    return binary_version.read_version_without_executing(path, dtcommon.run, receipt_reader)


def take_app_owner(entry: CliTool, app_owners: Dict[str, str]) -> bool:
    """Whether the app bundle this file really lives in is kept current by somebody other than
    autopkg; if so the tool records that owner and is matched to no recipe.

    The bundle is the unit that gets patched, and light 3's classification has already said
    who patches it. `falconctl` is a symlink into Falcon.app, which munki manages, and matched
    `CrowdStrike Falcon` by name: its check failed for want of CrowdStrike credentials, a
    failure about software nobody here updates. A tool in an app autopkg does judge is
    `refuse_another_apps_recipe`'s question instead, so `ksdiff` keeps Kaleidoscope's recipe.
    """
    bundle = enclosing_bundle_path(entry["path"])
    state = app_owners.get(bundle, "") if bundle else ""
    if state not in OWNER_NOTES:
        return False
    entry["owner"] = state
    entry["recipe_note"] = "ships inside {}, and {}".format(
        os.path.basename(bundle), OWNER_NOTES[state]
    )
    return True


def enclosing_bundle_path(path: str) -> str:
    """The outermost `.app` the file really lives in, symlinks resolved; "" outside one."""
    real = os.path.realpath(path)
    components = real.split(os.sep)
    for position, component in enumerate(components):
        if component.endswith(binary_version.APP_SUFFIX):
            return os.sep.join(components[: position + 1])
    return ""


def annotate_recipe(entry: CliTool, lookup: Dict[str, Dict[str, List[Any]]]) -> None:
    """Fill in the recipe shortname and types, if the org publishes any for this tool.

    Matched on the binary name and on an alias, because the two frequently differ: `gh` is
    published as `GitHubCLI` and `rg` as `ripgrep`. Nothing about the binary reveals that, so the
    map is hand-maintained and the mismatch is reported rather than silently missed.

    Everything an executable and a recipe can disagree about *within* the index - a per-
    architecture shortname, a product published under a name the file is not called, a family
    reachable only through a parent link - is `recipe_index.build_lookup`'s to bridge, and the
    keys it returns already have all three. The alias map is for what the index cannot say.
    """
    if entry["name"] in RECIPE_COLLISIONS:
        entry["recipe_note"] = RECIPE_COLLISIONS[entry["name"]]
        return
    for candidate, match in (
        (entry["name"], MATCH_NAME),
        (RECIPE_ALIASES.get(entry["name"], ""), MATCH_ALIAS),
    ):
        if not candidate:
            continue
        types = lookup.get(normalize(candidate))
        if types:
            apply_recipe_types(entry, types, candidate, match)
            refuse_another_apps_recipe(entry)
            return


def apply_recipe_types(entry: CliTool, types: Dict[str, List[Any]], key: str, match: str) -> None:
    """Fill the recipe fields from one lookup entry, which `match` says how the tool reached.

    `key` is the shortname the tool matched under, the fallback when no `.download` option
    names itself.
    """
    # The key the tool matched under, which is what `<recipe>.download` is built from
    # and is right for that: the download option is chosen the same way. Where a
    # *specific* recipe has to be named - the install - the shortname is taken from
    # the option itself below, because the two are no longer the same string.
    entry["recipe"] = preferred_shortname(types.get(CHECK_RECIPE_TYPE, [])) or key
    entry["install_recipe"] = preferred_shortname(types.get("install", []))
    entry["recipe_types"] = sorted(types)
    entry["recipe_match"] = match
    # repo_configured is a flag per option, not a filter, so the lookup happily reports
    # a recipe from a repo nobody added. Recording it here is what lets check_upstream
    # skip an autopkg run that can only fail - about 5s per unavailable tool.
    # `install` only, and the distinction is not a nuance. A `.pkg` recipe ends at
    # `PkgCreator`: it leaves a package in the recipe cache and installs nothing. An
    # `.install` recipe is that same chain plus the `Installer` processor, which is the
    # step that puts the binary on disk. Counting `pkg` here claimed a one-command fix
    # for glab and jq, where the only recipe builds an installer somebody must then find
    # and run by hand - a second command, and a privileged one.
    #
    # And only from a repo that is added. `make-override` resolves the recipe by name,
    # so an `.install` in a repo nobody added would be handed over as a one-command fix
    # that errors; a reachable `.download` beside it says nothing about the install.
    install = types.get("install", [])
    install_reachable = any(option.get("repo_configured") for option in install)
    entry["installable_types"] = ["install"] if install_reachable else []
    entry["buildable_types"] = [name for name in ("pkg",) if name in types]
    download = types.get(CHECK_RECIPE_TYPE, [])
    entry["recipe_available"] = any(option.get("repo_configured") for option in download)
    notes: List[str] = []
    if download and not entry["recipe_available"]:
        repos = sorted({str(option.get("repo", "")) for option in download})
        notes.append("repo not added: {}".format(", ".join(repos[:2])))
    if install and not install_reachable:
        repos = sorted({str(option.get("repo", "")) for option in install})
        notes.append("install recipe's repo not added: {}".format(", ".join(repos[:2])))
    entry["recipe_note"] = "; ".join(notes)


def enclosing_bundle_name(path: str) -> str:
    """The outermost `.app` the file really lives in, without the suffix; "" outside one.

    Outermost, matching `binary_version.version_from_bundle`, which reads that bundle's version.
    """
    bundle = os.path.basename(enclosing_bundle_path(path))
    return bundle[: -len(binary_version.APP_SUFFIX)] if bundle else ""


def refuse_another_apps_recipe(entry: CliTool) -> None:
    """Unmatch a tool that ships inside an app whose product its recipe is not.

    `docker` and `kubectl` here are symlinks into OrbStack.app, and matched `Docker` and
    `kubectl` by name: the version the inventory reads is OrbStack's bundle version, 2.2.5,
    so `kubectl` compared it with kubectl's upstream and was listed current, and both were
    offered an install recipe for a product OrbStack already ships them in. The bundle is the
    unit that gets patched, and light 3's app scan already has it. `ksdiff` in
    Kaleidoscope.app, matched to `Kaleidoscope`, is the case this keeps.
    """
    bundle = enclosing_bundle_name(entry["path"])
    if not bundle or not entry["recipe"]:
        return
    if any(
        names_agree(bundle, name) for name in (entry["recipe"], entry["install_recipe"]) if name
    ):
        return
    recipe = entry["recipe"]
    entry["recipe"] = ""
    entry["install_recipe"] = ""
    entry["recipe_types"] = []
    entry["installable_types"] = []
    entry["buildable_types"] = []
    entry["recipe_available"] = False
    entry["recipe_note"] = (
        "ships inside {}.app, which is not the `{}` recipe's product; the app's own update "
        "covers it".format(bundle, recipe)
    )


def refuse_app_recipes(
    tools: List[CliTool],
    lookup: Dict[str, Dict[str, List[Any]]],
    index: Dict[str, Any],
    repo_root: str,
    identifiers: Dict[str, str],
) -> None:
    """Unmatch a standalone tool from a recipe whose product is an app bundle that is not it.

    `refuse_another_apps_recipe`'s reverse. `/usr/local/bin/xcodes`, the command-line tool, 2.2.1,
    matched `XcodesApp` by name, because that recipe's NAME is `Xcodes`; it downloads and installs
    Xcodes.app, 4.2.1, so the tool was listed behind with an install that never touches it.

    Read from each option's own chain (`recipe_index.verified_product`), exact only: an option is
    refused when it verifies an item ending in `.app` and no identifier its requirement names is
    this file's pkg receipt id or signing identifier. An option whose identifier *is* this file's
    sorts first, so when `xcodes` and `XcodesApp` share a key the tool's own recipe is chosen
    whichever is listed first. A chain that cannot be read refuses nothing.

    Only a name or alias match from a file outside every app bundle is asked: a receipt-package
    match is evidence about this file already, and a tool inside a bundle is the other refusal's.
    """
    if not index or not repo_root:
        return
    products: Dict[str, recipe_index.VerifiedProduct] = {}
    for tool in tools:
        if tool["recipe_match"] not in (MATCH_NAME, MATCH_ALIAS) or not tool["recipe"]:
            continue
        if enclosing_bundle_path(tool["path"]):
            continue
        key, types = matched_types(tool, lookup)
        if not types:
            continue
        own = {tool["receipt_package"], identifiers.get(tool["path"], "")} - {""}
        kept: Dict[str, List[Any]] = {}
        refused: List[Tuple[Any, recipe_index.VerifiedProduct]] = []
        for recipe_type, options in types.items():
            ours: List[Any] = []
            others: List[Any] = []
            for option in options:
                identifier = str(option.get("identifier", ""))
                if identifier not in products:
                    products[identifier] = recipe_index.verified_product(
                        identifier, index, repo_root
                    )
                product = products[identifier]
                if own & set(product["identifiers"]):
                    ours.append(option)
                elif product["app_bundle"]:
                    refused.append((option, product))
                else:
                    others.append(option)
            if ours or others:
                kept[recipe_type] = ours + others
        if not refused and all(kept.get(name, []) == options for name, options in types.items()):
            continue
        if CHECK_RECIPE_TYPE in types and CHECK_RECIPE_TYPE not in kept:
            refuse_app_recipe(tool, refused, own)
            continue
        before = tool["recipe"], tool["install_recipe"]
        apply_recipe_types(tool, kept, key, tool["recipe_match"])
        dtcommon.log(
            "cli tools: {}: {} -> {}, passing over {}".format(
                tool["name"],
                "/".join(before),
                "/".join((tool["recipe"], tool["install_recipe"])),
                ", ".join(sorted({str(option.get("identifier", "")) for option, _ in refused}))
                or "nothing",
            )
        )


def matched_types(
    tool: CliTool, lookup: Dict[str, Dict[str, List[Any]]]
) -> Tuple[str, Dict[str, List[Any]]]:
    """(the name a tool's recipe was matched under, that lookup entry), ("", {}) if none is found.

    Asked again rather than recorded, in annotate_recipe's order over the file's own name and
    every alias `collapse_aliases` folded into it. An entry offering none of the tool's recipes is
    not the one it matched, and answers nothing.
    """
    for name in [tool["name"]] + list(tool["aliases"]):
        for candidate in (name, RECIPE_ALIASES.get(name, "")):
            types = lookup.get(normalize(candidate)) if candidate else None
            if not types:
                continue
            # A set comprehension of every option's shortname in the entry.
            offered = {
                str(option.get("shortname", "")) for options in types.values() for option in options
            }
            if offered & {tool["recipe"], tool["install_recipe"]} or tool["recipe"] == candidate:
                return candidate, types
    return "", {}


def refuse_app_recipe(
    tool: CliTool, refused: List[Tuple[Any, recipe_index.VerifiedProduct]], own: Set[str]
) -> None:
    """Clear the tool's recipe fields and say which app the refused `.download` installs."""
    download = [pair for pair in refused if pair[0].get("recipe_type") == CHECK_RECIPE_TYPE]
    option, product = (download or refused)[0]
    app = next(item for item in product["items"] if item.endswith(recipe_index.APP_BUNDLE_SUFFIX))
    signed = ""
    if product["identifiers"] and own:
        signed = ": it verifies {} signed as {}, and this file is {}".format(
            app, ", ".join(product["identifiers"]), ", ".join(sorted(own))
        )
    tool["recipe"] = ""
    tool["install_recipe"] = ""
    tool["recipe_types"] = []
    tool["installable_types"] = []
    tool["buildable_types"] = []
    tool["recipe_available"] = False
    tool["recipe_note"] = "the `{}` recipe installs {}, not this command-line tool{}".format(
        option.get("shortname", ""), app, signed
    )
    dtcommon.log("cli tools: {}: {}".format(tool["name"], tool["recipe_note"]))


# Below this length a name is matched whole only, so `go` cannot vouch for `google`.
NAME_CONTAINMENT_MINIMUM = 4


def names_agree(first: str, second: str) -> bool:
    """Whether two names could be one product: equal once normalized, or one containing the
    other when the shorter is long enough to mean something (`falcon`, `crowdstrikefalcon`)."""
    shorter, longer = sorted((normalize(first), normalize(second)), key=len)
    if not shorter:
        return False
    return shorter == longer or (len(shorter) >= NAME_CONTAINMENT_MINIMUM and shorter in longer)


# Binary name -> recipe shortname, where they differ. Nothing in the binary implies these.
# Executable name -> the name munki's catalog uses, where it differs from both the executable
# and the recipe shortname. MacAdmins Python is published as `MacadminsPython` and enforced as
# `python_recommended_signed`; nothing derives one from the other.
MUNKI_ITEM_ALIASES = {
    "managed_python3": "python_recommended_signed",
    "munki-python": "python_recommended_signed",
}
# Executable name -> the shortname the org publishes the *product* under. Nothing about a
# binary reveals this, so the map is hand-maintained and each entry is evidence somebody
# checked. The executable is frequently not the unit of patching: nineteen binaries under
# /usr/local/MacGPG2/bin are one product, and `gpg` is the only one a person invokes.
RECIPE_ALIASES = {
    "gh": "GitHubCLI",
    "rg": "ripgrep",
    # Confirmed by inspecting the binary: this is Bazelisk, the launcher that fetches Bazel per
    # `.bazelversion`, not Bazel. Embedded strings include BAZELISK_HOME and a Bazelisk/%s agent.
    "bazel": "bazelisk",
    "cr": "CodeRabbit",
    "aws": "AWSCLI",
    "aws_completer": "AWSCLI",
    "session-manager-plugin": "AWSSessionManagerPlugin",
    "gpg": "GPGSuite",
    "gpg2": "GPGSuite",
    "ksdiff": "Kaleidoscope",
    "gofmt": "Go",
    "turboctl": "Turbo",
    "santactl": "santa",
    "falconctl": "CrowdStrikeFalcon",
    "warp-cli": "CloudflareWARP",
    "managed_python3": "MacadminsPython",
    "munki-python": "MacadminsPython",
    "managedsoftwareupdate": "munkitools",
    "munkiimport": "munkitools",
    "makepkginfo": "munkitools",
    "manifestutil": "munkitools",
    "iconimporter": "munkitools",
    "repoclean": "munkitools",
    "removepackages": "munkitools",
    "makecatalogs": "munkitools",
    "ffprobe": "FFmpeg",
    "npm": "nodejslts",
    "node": "nodejslts",
}


def preferred_shortname(options: List[Any]) -> str:
    """The shortname of the option a run would use, or "" when there is none.

    Same preference the rest of the pipeline applies - a repo already added beats one that is
    not - and `build_lookup` has already ordered these so the recipe actually called what was
    asked for comes first, with a build for this machine's architecture ahead of a foreign one.
    Taking `options[0]` after that ordering is what makes `FFmpeg-arm64` rather than
    `FFmpeg-amd64` the name that reaches a command.
    """
    for option in options:
        if option.get("repo_configured"):
            return str(option.get("shortname", ""))
    return str(options[0].get("shortname", "")) if options else ""


def normalize(name: str) -> str:
    """Same collapsing rule the app matcher uses, so both sides agree on a shortname."""
    return re.sub(r"[^a-z0-9]+", "", name.lower())


RECEIPT_CACHE_FILENAME = "receipt-versions.json"
# Per-file `pkgutil --file-info` answers, kept apart from the sweep's: measured on 2026-11-04 the
# two disagree about coverage - of 92 tools the per-file question answered 30 and the sweep 19,
# 18 answered only by the first and 7 only by the second - so neither replaces the other. The
# per-file answers cost 86 spawns and 4.6s a run before they were cached.
RECEIPT_FILE_CACHE_FILENAME = "receipt-file-versions.json"
# {real path: enforced package id} from `munki_package_owners`, keyed on the receipts token.
MUNKI_PACKAGE_CACHE_FILENAME = "munki-tool-packages.json"
# The shape of cli-tools.json. Read by resolutions and by coverage_report.
# 2: every tool has `install_recipe`. A reader cannot infer it from a v1 file - the whole
# point is that it is not `<recipe>.install` - so an older inventory is refused rather than
# guessed at, and one light run repopulates it.
INVENTORY_SCHEMA = 2


def receipts_token() -> str:
    """A cheap stand-in for "have any packages been installed since last time".

    The receipts directory's mtime moves when a package is added or removed, and the plist
    count catches the case where one replaces another inside the same second. Both are two
    `stat` calls against a sweep that costs seconds, which is the whole point of having a token.

    It answers for the receipts and for nothing else, which is why `receipt_versions` checks
    the answered files separately: a tool that rewrites its own binary changes the answer
    without touching a receipt.
    """
    try:
        changed = os.stat(binary_version.RECEIPTS_DIRECTORY).st_mtime_ns
    except OSError:
        return ""
    return "{}:{}".format(
        changed, len(glob.glob(os.path.join(binary_version.RECEIPTS_DIRECTORY, "*.plist")))
    )


def file_mtime_ns(path: str) -> int:
    """The file's modification time, or 0 when it cannot be read.

    Symlinks are followed, matching `versions_from_receipt_boms`: `~/bin/cr` and
    `/usr/local/bin/coderabbit` are one file and have to produce one answer.
    """
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def cached_receipt_reader(
    support_dir: str,
) -> Tuple[Callable[[str], str], Callable[[], None], Callable[[str], str]]:
    """(reader, save, package): `receipt_for` answered from a cache, the call that keeps it, and
    the package id behind the reader's last answer for a path.

    An answer stands while the receipts token matches - no package installed or removed - and
    the file it was read for is the same file: same resolved path, same mtime. Either moving
    re-asks `pkgutil`. Empty answers are cached too, since "no receipt claims this" is the
    common answer and the expensive one to repeat. `support_dir` empty disables the cache.

    A version is kept only with the package it came from, which `receipt_refusal` needs: an
    entry with a version and no package is re-asked once rather than trusted unexamined.
    """
    token = receipts_token()
    cache_path = os.path.join(support_dir, RECEIPT_FILE_CACHE_FILENAME) if support_dir else ""
    entries: Dict[str, Dict[str, Any]] = {}
    if cache_path:
        try:
            with open(cache_path) as handle:
                stored = json.load(handle)
            if isinstance(stored, dict) and stored.get("receipts_token") == token:
                entries = {
                    str(path): entry
                    for path, entry in (stored.get("files") or {}).items()
                    if isinstance(entry, dict)
                }
        except (OSError, ValueError):
            entries = {}
    changed = [False]

    def reader(path: str) -> str:
        real = os.path.realpath(path)
        mtime = file_mtime_ns(path)
        held = entries.get(path)
        if (
            held
            and held.get("real") == real
            and held.get("mtime") == mtime
            and (not held.get("version") or held.get("package"))
        ):
            return str(held.get("version", ""))
        version, package_id = binary_version.receipt_for(path, dtcommon.run)
        entries[path] = {"real": real, "mtime": mtime, "version": version, "package": package_id}
        changed[0] = True
        return version

    def package(path: str) -> str:
        return str((entries.get(path) or {}).get("package", ""))

    def save() -> None:
        if not cache_path or not changed[0]:
            return
        write_error = artifacts.write_json_atomically(
            cache_path, {"receipts_token": token, "files": entries}
        )
        if write_error:
            # The next run asks pkgutil again. Wasteful, never wrong.
            dtcommon.log("cli tools: receipt file cache not written: " + write_error)

    return reader, save, package


def receipt_versions(paths: List[str], support_dir: str) -> Dict[str, Tuple[str, str]]:
    """{path: (version, package id)} from the receipt bills of materials, cached until a package
    changes. ("", "") means no receipt claims the path.

    The sweep is 3.1s here, which is too much to pay on every run for the three tools it
    answers - so it is paid once and remembered. "No receipt claims this" is cached too, or the
    31 tools nothing can answer would trigger the same sweep every time.

    A cached version is only true of the file that was on disk when it was read, and the
    receipts token cannot see that file change. `coderabbit` is the worked example: it replaces
    its own binary, the receipt still says 0.6.5, `receipts_from_boms` already refuses a
    receipt older than the file it claims - and the cached answer from before the self-update
    was served anyway, for 70 days, reporting a tool the operator had already updated as behind
    upstream. So each answered path records the mtime it was answered from, and an answer whose
    file has moved since is dropped and re-swept. An *empty* answer cannot go stale this way:
    no receipt claimed the path, and rewriting a file does not create one. An answer with no
    package recorded beside it is re-swept too, since `receipt_refusal` cannot test it.

    `support_dir` empty disables the cache, which is what the tests use.
    """
    token = receipts_token()
    cached: Dict[str, Tuple[str, str]] = {}
    answered_from: Dict[str, int] = {}
    cache_path = os.path.join(support_dir, RECEIPT_CACHE_FILENAME) if support_dir else ""
    if cache_path:
        try:
            with open(cache_path) as handle:
                stored = json.load(handle)
            if isinstance(stored, dict) and stored.get("receipts_token") == token:
                packages = stored.get("packages") or {}
                cached = {
                    str(path): (str(version), str(packages.get(path, "")))
                    for path, version in (stored.get("versions") or {}).items()
                }
                answered_from = {
                    str(key): int(value)
                    for key, value in (stored.get("answered_from") or {}).items()
                    if isinstance(value, int)
                }
        except (OSError, ValueError, AttributeError):
            cached = {}
            answered_from = {}
        # A cache written before this file recorded mtimes or packages has no entry to compare,
        # so every answer in it is re-swept once rather than trusted.
        cached = {
            path: answer
            for path, answer in cached.items()
            if not answer[0] or (answer[1] and answered_from.get(path) == file_mtime_ns(path))
        }
    missing = [path for path in paths if path not in cached]
    if not missing:
        return {path: cached.get(path, ("", "")) for path in paths}
    # Read before the sweep, so an answer records the file it was actually read from. Taking it
    # afterwards would stamp a version onto a file that changed while the sweep was running.
    swept_from = {path: file_mtime_ns(path) for path in missing}
    found = binary_version.receipts_from_boms(missing, dtcommon.run)
    cached.update(found)
    for path, (version, _) in found.items():
        if version:
            answered_from[path] = swept_from.get(path, 0)
    if cache_path:
        dtcommon.log(
            "cli tools: receipt sweep for {}, {} answered".format(
                dtcommon.counted(len(missing), "path"),
                sum(1 for version, _ in found.values() if version),
            )
        )
        # Dict comprehensions splitting each answer into the two maps the file keeps; only
        # answered paths have a package and the mtime they were answered from, see above.
        stored_cache = {
            "receipts_token": token,
            "versions": {path: version for path, (version, _) in cached.items()},
            "packages": {path: package for path, (version, package) in cached.items() if version},
            "answered_from": {
                path: answered_from[path]
                for path in cached
                if cached[path][0] and path in answered_from
            },
        }
        write_error = artifacts.write_json_atomically(cache_path, stored_cache)
        if write_error:
            # The next run sweeps again. Wasteful, never wrong.
            dtcommon.log("cli tools: receipt cache not written: " + write_error)
    return {path: cached.get(path, ("", "")) for path in paths}


def upstream_window_for(name: str) -> int:
    """This tool's share of the convergence window, between three quarters of it and all of it.

    Deterministic in the name and nothing else. Wall-clock jitter would spread one cohort and
    build the next, and a random draw per run would make a tool's freshness unreproducible -
    the figure would change depending on which side of a coin flip a re-scan landed on.
    """
    digest = hashlib.sha256(name.encode("utf-8", "replace")).digest()
    share = int.from_bytes(digest[:4], "big") / float(0xFFFFFFFF)
    return int(TIGHTEST_CONVERGENCE_WINDOW_SECONDS * (1 - UPSTREAM_SPLAY_FRACTION * share))


def load_upstream_cache(
    support_dir: str, include_stale: bool = False, filename: str = UPSTREAM_CACHE_FILENAME
) -> Dict[str, Dict[str, Any]]:
    """Fresh entries only, keyed by tool name. A corrupt or absent file caches nothing.

    `include_stale` keeps every dated figure whatever its age, for the one caller with a use
    for an old one: an ask GitHub refused, which keeps the last figure rather than none.
    """
    path = os.path.join(support_dir, filename)
    try:
        with open(path) as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(stored, dict):
        return {}
    now = int(time.time())
    fresh: Dict[str, Dict[str, Any]] = {}
    for name, entry in stored.get("tools", {}).items():
        if not isinstance(entry, dict) or not entry.get("upstream_version"):
            continue
        fetched = entry.get("fetched_epoch")
        if not isinstance(fetched, int):
            continue
        # Per-entry, not one stamp for the file: a tool checked ten minutes ago should not have
        # its age reset by another tool being checked now.
        if include_stale or now - fetched <= upstream_window_for(str(name)):
            fresh[str(name)] = entry
    return fresh


def save_upstream_cache(
    support_dir: str,
    tools: List[CliTool],
    served: Optional[Dict[str, Dict[str, Any]]] = None,
    filename: str = UPSTREAM_CACHE_FILENAME,
    unresolved: Optional[Dict[str, Dict[str, Any]]] = None,
) -> None:
    """Successes only, scoped to what is installed now, and `unresolved` apart from them.

    An unresolved version is never written, so a tool whose check failed is re-asked rather than
    remembered as unknown for an hour - the same rule the store-version cache follows, and for
    the same reason: a cached absence looks identical to a cached answer.

    `served` is what this run read out of the cache rather than fetched, and each of those keeps
    the time it was really fetched at. Stamping every entry with `now` made the field a claim
    the file could not support - a figure two runs old dated to this minute - and it rebuilt the
    cohort on every pass: a run that asked the network for nothing still reset all eighteen
    clocks to the same instant, so they expired together for ever.

    `unresolved` is written under its own key, which `load_upstream_cache` never reads, so an
    ask remembered as unresolved can only be served as `unknown`, never as a figure.
    """
    now = int(time.time())
    remembered = served or {}
    payload = {
        "schema": 1,
        "tools": {
            tool["name"]: {
                "upstream_version": tool["upstream_version"],
                "upstream_source": tool.get("upstream_source") or UPSTREAM_FROM_CHECK_OUTPUT,
                # What answered, so a figure from a recipe the check no longer runs is not served.
                "target": check_target(tool),
                "inputs": dict(tool.get("download_inputs") or {}),
                "fetched_epoch": int(
                    remembered.get(tool["name"], {}).get("fetched_epoch", now)
                    if remembered.get(tool["name"], {}).get("upstream_version")
                    == tool["upstream_version"]
                    else now
                ),
            }
            for tool in tools
            if tool.get("upstream_version")
        },
    }
    if unresolved:
        payload["unresolved"] = unresolved
    path = os.path.join(support_dir, filename)
    write_error = artifacts.write_json_atomically(path, payload)
    if write_error:
        dtcommon.log("cli upstream cache not written: " + write_error)


def check_upstream(
    tools: List[CliTool],
    autopkg: str,
    cache_dir: str,
    runner: Runner = dtcommon.run,
    support_dir: str = "",
    cache_filename: str = UPSTREAM_CACHE_FILENAME,
    stage: str = UPSTREAM_STAGE,
    memo_mode: str = version_memo.MODE_OFF,
    gate: Optional[github_budget.Gate] = None,
    unresolved_seconds: int = 0,
    downloads: Optional[download_gate.Gate] = None,
) -> Dict[str, float]:
    """Fill in the newest-upstream figure per tool, from the recipe that already resolves it.

    Returns each ask's own wall time in seconds, keyed by the name of the tool that asked, timed
    inside the worker so it is that ask's cost and not its queue wait. A tool the cache answered,
    or one sharing another tool's ask, has no entry: it cost nothing this run.

    The one function here that needs the network, and it reports rather than fails: a tool with no
    `.download` recipe is skipped with both fields left empty, and one whose check resolved
    nothing comes out `unknown`. `runner` is a parameter so the parsing and comparison can be
    exercised against captured output with no autopkg run at all.

    A cached figure inside the tightest convergence window is used instead of asking again, which
    is what keeps a repeat manual re-scan cheap: the first pass pays for every tool, the next
    pays for none. `support_dir` empty disables the cache entirely, which is what the tests use.

    An ask GitHub refuses for its rate limit is asked once, like every other: nothing here
    retries, and GitHub's window is an hour, so asking again inside one run buys nothing. It
    keeps the last figure the cache has for the tool, at any age, dated by when that figure
    was fetched; with none, the tool is `unknown`, as any unresolved ask is.

    `cache_filename` and `stage` let pkg_receipts ask the same way for packages. The cache is
    scoped to the tools it is handed, so a second caller sharing the file would erase the first
    caller's figures on every save; each caller keeps its own.

    `memo_mode` is `AutopkgVersionMemo`'s value, which a caller reads from its config: the
    downloads a `--check` leaves are read through `version_memo` unless it is `off`, the default
    here, or there is no `support_dir`.

    `gate` is light 3's `github_budget.Gate`: while it is closed, a tool whose `.download` asked
    GitHub before (its receipts say so) is not asked, and keeps its last figure as a refused ask
    does, with the gate's reason as `upstream_refused`. A refusal here closes it for the rest of
    the run. `unresolved_seconds` above 0 remembers an ask that resolved nothing for that long,
    under the file's `unresolved` key, and serves it as `unknown` without asking: never as a
    figure, so it can never read as current.

    `downloads` is light 3's `download_gate.Gate`: on a low data connection a tool whose
    `.download` last left more than the threshold, or nothing recorded, is not asked, and keeps its
    last figure as a refused ask does, with the gate's `not asked: low data connection; ...` as
    `upstream_refused`. Like a refusal it is not remembered as unresolved.
    """
    memo = version_memo.open_memo(support_dir, memo_mode)
    cached = load_upstream_cache(support_dir, filename=cache_filename) if support_dir else {}
    # The unresolved asks still inside their window, for the caller that keeps them.
    unresolved_held = (
        load_unresolved(support_dir, cache_filename, unresolved_seconds)
        if support_dir and unresolved_seconds > 0
        else {}
    )
    # Every dated figure, for a refused ask to keep. Read once, beside the fresh view above.
    kept = (
        load_upstream_cache(support_dir, include_stale=True, filename=cache_filename)
        if support_dir
        else {}
    )
    must_ask: List[CliTool] = []
    for tool in tools:
        if tool.get("signing") == SIGNING_APPLE_OS:
            # Excluded before the network, not filtered out of the report afterwards. The
            # comparison is not merely unactionable, it is not a comparison: /usr/bin/jq is
            # `jq-1.7.1-apple`, Apple's own build with Apple's own patches, and the public
            # 1.8.2 is not what it tracks. Everything under /usr/bin is on the sealed system
            # volume, so the version there moves when softwareupdate moves it and at no other
            # time. Skipping the fetch also spares one autopkg process per OS-provided tool.
            tool["currency"] = CURRENCY_OS_OWNED
            continue
        if not download_check_argv(tool, autopkg, cache_dir):
            continue
        remembered = cached.get(tool["name"], {})
        if remembered.get("upstream_version") and same_target(remembered, tool):
            tool["upstream_version"] = str(remembered["upstream_version"])
            tool["upstream_source"] = cached_source(remembered)
            tool["currency"] = tool_currency(tool["version"], tool["upstream_version"], tool)
            continue
        held = unresolved_held.get(tool["name"])
        if held:
            tool["currency"] = CURRENCY_UNKNOWN
            tool["upstream_unread"] = "{} (asked {}; not asked again before {})".format(
                held.get("unread") or "the check resolved no version",
                epoch_stamp(int(held["fetched_epoch"])),
                epoch_stamp(int(held["fetched_epoch"]) + unresolved_seconds),
            )
            continue
        must_ask.append(tool)

    def timed_ask(tool: CliTool) -> Tuple[Tuple[str, str, str, str, str], float]:
        """ask_one's answer and its own seconds, the whole ask including any download read."""
        mark = dtcommon.stage_mark()
        answer = ask_one(tool)
        return answer, dtcommon.stage_mark() - mark

    def ask_one(tool: CliTool) -> Tuple[str, str, str, str, str]:
        """(newest-upstream figure, GitHub's refusal, the figure's source, why there is none,
        when the memo's answer was read) for one tool. Returns rather than assigns, so nothing
        shared is written from a worker thread and the caller stays the only place a tool is
        mutated; the gate, which locks, is the one exception."""
        argv = download_check_argv(tool, autopkg, cache_dir)
        # Read per ask rather than once, so a refusal from a sibling closes the asks still queued.
        closed = (
            github_budget.closed_note(gate)
            if gate is not None and asked_github(cache_dir, tool)
            else ""
        )
        if closed:
            return "", closed, "", "", ""
        # Sized by the folder the last ask by this shortname wrote into: unknown is not small.
        skipped = ""
        if download_gate.skips(downloads):
            folder = tool.get("download_identifier") or download_gate.download_identifier(
                cache_dir, tool["recipe"]
            )
            last_bytes = download_gate.last_download_bytes(cache_dir, folder)
            skipped = download_gate.skip_note(downloads, last_bytes)
        if skipped:
            download_gate.record_skip(downloads, stage, tool["name"])
            return "", skipped, "", "", ""
        started = time.time()
        code, stdout, stderr = runner(argv, CHECK_TIMEOUT)
        del code  # a run that ends in failure still often contains a version resolved before it
        # No report plist for this ask, so its receipt states the bytes (transfer_bytes): the
        # same receipt upstream_from_download reads, found by the identifier the ask ran.
        footprint.note_transfer(
            "autopkg",
            transfer_bytes.receipt_download_bytes(
                download_versions.ask_receipt(
                    cache_dir, tool["recipe"], tool.get("download_identifier", ""), started
                )
            ),
        )
        # Both streams: the recipe-failure summary is logged to stdout and "Failed." to stderr.
        output = stdout + stderr
        upstream = parse_upstream_version(output)
        if upstream:
            return upstream, "", UPSTREAM_FROM_CHECK_OUTPUT, "", ""
        # A refusal matters only when it cost the figure: a version resolved before a later
        # processor was refused is still a measurement.
        refusal = github_refusal(output)
        if refusal:
            github_budget.note_refusal(gate, refusal)
            return "", refusal, "", "", ""
        upstream, source, unread, read_utc = upstream_from_download(
            tool, cache_dir, started, runner, memo
        )
        # The run's own output says why when its receipt could not: one autopkg wrote none for.
        untrusted = download_versions.untrusted_chain(output)
        if not upstream and untrusted and download_versions.UNTRUSTED_CHAIN_REASON not in unread:
            unread = "the check failed: " + untrusted
        return upstream, "", source, unread, read_utc

    # One autopkg process each, all of it waiting on the network, so these overlap rather than
    # queue. Measured cold this stage was 11.5s for seven tools and 1.1s with the cache warm,
    # which is why only the uncached ones reach the pool.
    #
    # The count is published as each finishes because this is the stage that made a working
    # light look hung: one `autopkg run --check` per uncached tool, minutes of it on a cold
    # cache, and nothing said so until every one had returned.
    # One ask per invocation and package: the tools one package installs reach one recipe, and
    # `/usr/local/bin/git` brings four `git-*` wrappers to AppleCLTools with it. The package is
    # part of the key because it picks which component of a download answers.
    def ask_key(tool: CliTool) -> Tuple[Tuple[str, ...], str]:
        # .get: pkg_receipts and older callers hand over records built before the field.
        return tuple(download_check_argv(tool, autopkg, cache_dir)), tool.get("receipt_package", "")

    # A dict comprehension in reverse, so the first tool in inventory order asks for its group.
    asking = {ask_key(tool): tool for tool in reversed(must_ask)}
    asked = list(reversed(list(asking.values())))
    timed_answers = dtcommon.in_parallel(
        timed_ask,
        asked,
        on_complete=lambda finished, total: progress.publish(
            support_dir, LIGHT_KEY, stage, finished, total
        ),
    )
    # Dict comprehensions: each asking tool's key to the answer its one ask returned, and each
    # asking tool's name to what that ask cost.
    answered = {ask_key(tool): answer for tool, (answer, _) in zip(asked, timed_answers)}
    seconds_by_tool = {tool["name"]: seconds for tool, (_, seconds) in zip(asked, timed_answers)}
    # `served` is what keeps its original fetch time in the cache, which a kept figure has to:
    # restamped, it would read as fresh and stop being asked for.
    served = dict(cached)
    for tool in must_ask:
        upstream, refusal, source, unread, read_utc = answered[ask_key(tool)]
        tool["upstream_refused"] = refusal
        tool["upstream_memo_utc"] = read_utc
        last = kept.get(tool["name"], {})
        if refusal and last.get("upstream_version"):
            upstream = str(last["upstream_version"])
            source = cached_source(last)
            tool["upstream_carried_from_utc"] = epoch_stamp(int(last["fetched_epoch"]))
            tool["upstream_memo_utc"] = ""
            served[tool["name"]] = last
        tool["upstream_version"] = upstream
        tool["upstream_source"] = source
        tool["upstream_unread"] = unread
        tool["currency"] = tool_currency(tool["version"], upstream, tool)
        # A refusal is not remembered: the gate decides when GitHub is asked again.
        if unresolved_seconds > 0 and not upstream and not refusal:
            unresolved_held[tool["name"]] = {"fetched_epoch": int(time.time()), "unread": unread}
    from_downloads = [
        tool["name"]
        for tool in must_ask
        if tool["upstream_source"].startswith(DOWNLOAD_SOURCE_PREFIX)
    ]
    if must_ask:
        dtcommon.log(
            "{}: {} asked for {}, {} answered by the download their check left{}".format(
                stage,
                len(asked),
                dtcommon.counted(len(must_ask), "tool"),
                len(from_downloads),
                ": " + ", ".join(sorted(from_downloads)) if from_downloads else "",
            )
        )
    version_memo.save(memo)
    if support_dir:
        # A dict comprehension: the remembered unresolved asks of the tools handed over.
        names = {tool["name"] for tool in tools}
        unresolved = {name: held for name, held in unresolved_held.items() if name in names}
        save_upstream_cache(
            support_dir, tools, served=served, filename=cache_filename, unresolved=unresolved
        )
    return seconds_by_tool


def load_unresolved(
    support_dir: str, filename: str, window_seconds: int
) -> Dict[str, Dict[str, Any]]:
    """The asks that resolved nothing less than `window_seconds` ago, keyed by tool name."""
    try:
        with open(os.path.join(support_dir, filename)) as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return {}
    found = stored.get("unresolved") if isinstance(stored, dict) else None
    now = int(time.time())
    held: Dict[str, Dict[str, Any]] = {}
    for name, entry in (found if isinstance(found, dict) else {}).items():
        fetched = entry.get("fetched_epoch") if isinstance(entry, dict) else None
        if isinstance(fetched, int) and 0 <= now - fetched < window_seconds:
            held[str(name)] = {"fetched_epoch": fetched, "unread": str(entry.get("unread", ""))}
    return held


# Every download_versions source starts so; a check-output figure does not.
DOWNLOAD_SOURCE_PREFIX = "download-"


def cached_source(entry: Dict[str, Any]) -> str:
    """A cached figure's source. An entry written before sources were recorded came from the
    check's output, the only source there was."""
    return str(entry.get("upstream_source") or UPSTREAM_FROM_CHECK_OUTPUT)


def upstream_from_download(
    tool: CliTool,
    cache_dir: str,
    started: float,
    runner: Runner,
    memo: Optional[version_memo.Memo] = None,
) -> Tuple[str, str, str, str]:
    """(figure, source, why none, when the memo's answer was read) from the artifact a `--check`
    that printed no version left.

    Only this run's receipt names the download, so a download an earlier run left is never read
    as this one's: TailScale's check here fails before its download step and has a zip from a
    month ago beside it. The figure is the package's own statement for the tool's receipt
    package (`download_versions`), never a file name; a leading `v` or `go` comes off it for the
    same reason `parse_upstream_version` takes one off. With `memo` live, a download already read
    under the same recipe, URL, ETag and length answers from it and is not opened.
    """
    receipt = download_versions.ask_receipt(
        cache_dir, tool["recipe"], tool.get("download_identifier", ""), started
    )
    _, download, unread = download_versions.offer_in_receipt(receipt)
    if unread:
        return "", "", unread, ""
    package_id = tool.get("receipt_package", "")
    key, remembered = version_memo.consult(memo, receipt, "package:" + package_id)
    # Only an entry with a version: a build alone is no figure for a tool.
    if key and remembered.get("version"):
        version_memo.used(key, remembered)
        return (
            version_shaped(remembered["version"]),
            remembered["source"],
            "",
            remembered["read_utc"],
        )
    version, build, source, unread = download_versions.version_in_download(
        download, package_id=package_id, runner=runner
    )
    version_memo.settle(memo, key, version_memo.READER_DOWNLOAD, (version, build, source), unread)
    if not version:
        return "", "", unread, ""
    return version_shaped(version), source, "", ""


def github_refusal(output: str) -> str:
    """The line where GitHub refused autopkg for its rate limit, or "" when nothing did.

    Shared with light 3's recipe checks, which see the same processor fail the same way. Only a
    line naming GitHub counts; see GITHUB_REFUSAL.
    """
    for line in output.splitlines():
        if "github" in line.lower() and GITHUB_REFUSAL.search(line):
            return line.strip()
    return ""


def epoch_stamp(epoch: int) -> str:
    """A cache's fetch time in the `utc_stamp` format every artifact dates itself with."""
    moment = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def has_download_recipe(tool: CliTool) -> bool:
    """Whether the AutoPkg index has a `.download` recipe for this tool, added on this Mac or not.

    What installing autopkg and adding the recipe's repo would let `check_upstream` ask about;
    Apple's own binaries are never asked, so they never count.
    """
    return (
        bool(tool.get("recipe"))
        and CHECK_RECIPE_TYPE in tool.get("recipe_types", [])
        and tool.get("signing") != SIGNING_APPLE_OS
    )


def download_check_argv(tool: CliTool, autopkg: str, cache_dir: str) -> List[str]:
    """The invocation that reports newest-upstream for one tool, or [] when nothing owns it.

    `[]` covers both halves of "reported, never failed" - a tool the org publishes no recipe for,
    `munkipkg` today, and one whose recipes exist but include no `.download`. CACHE_DIR is passed
    per-invocation rather than set as a preference, so a check never consumes a change out of the
    operator's own cache. Cache warmth does not change the answer the way it does for light 3's
    app checks: `%version%` is resolved by the recipe's info provider whether or not the download
    that follows turns out to be new.
    """
    if not tool["recipe"] or CHECK_RECIPE_TYPE not in tool["recipe_types"]:
        return []
    # A recipe in the org is not a recipe on this machine. Running autopkg against one whose
    # repo was never added spends ~5s to learn "No valid recipe found", which the index could
    # have told us for free - ffmpeg is the live example.
    if not tool.get("recipe_available", True):
        return []
    argv = [autopkg, "run", "-q", CHECK_VERBOSITY, "--check", check_target(tool)]
    # The `.install` override's inputs first, so CACHE_DIR after them always names the private
    # cache; autopkg lays `-k` values over the recipe's own Input (`process_cli_overrides`).
    for key, value in sorted((tool.get("download_inputs") or {}).items()):
        argv.extend(["-k", "{}={}".format(key, value)])
    if cache_dir:
        argv.extend(["-k", "CACHE_DIR=" + cache_dir])
    return argv


def check_target(tool: Mapping[str, Any]) -> str:
    """What the upstream check runs: the override's own `.download` by identifier, else by name."""
    pinned = tool.get("download_identifier", "")
    return pinned or "{}.{}".format(tool.get("recipe", ""), CHECK_RECIPE_TYPE)


def same_target(remembered: Dict[str, Any], tool: CliTool) -> bool:
    """Whether a cached figure was answered by the recipe this tool's check runs now.

    A figure cached before targets were recorded was answered by name, so it stands for an
    unpinned tool and not for a pinned one, whose check now runs another recipe.
    """
    # The inputs too: a figure asked with the recipe's defaults is not one for the override's.
    if dict(remembered.get("inputs") or {}) != dict(tool.get("download_inputs") or {}):
        return False
    recorded = str(remembered.get("target") or "")
    if recorded:
        return recorded == check_target(tool)
    return not tool.get("download_identifier", "")


def asked_github(cache_dir: str, tool: CliTool) -> bool:
    """Whether this tool's last `.download` check asked GitHub, from the receipts it wrote.

    By identifier for a pinned check, whose receipts are named for the identifier; by `<recipe>`
    otherwise, as autopkg names a receipt for the argument minus its last extension.
    """
    pinned = tool.get("download_identifier", "")
    if pinned:
        return github_budget.recipe_uses_github(cache_dir, pinned)
    return github_budget.download_uses_github(cache_dir, tool["recipe"])


def pin_downloads(tools: List[CliTool], found_pins: Dict[str, override_download.Pin]) -> None:
    """Point each tool's upstream check at its override's own `.download`, where one is reached.

    Matched by the tool's install shortname, then the shortname it matched under, the names an
    override is filed by. A tool with no `.download` check today gets none from this: the pin
    changes which recipe answers, never whether one is asked.
    """
    if not found_pins:
        return
    for tool in tools:
        # .get: callers and tests hand over records built before every field existed.
        recipe = tool.get("recipe", "")
        if not recipe or CHECK_RECIPE_TYPE not in tool.get("recipe_types", []):
            continue
        pin = override_download.pinned(found_pins, [tool.get("install_recipe", ""), recipe])
        if pin is None:
            continue
        if pin["download"]:
            tool["download_identifier"] = pin["download"]
        else:
            dtcommon.log(
                "cli: {} keeps {}.download: its override's chain {}".format(
                    tool.get("name", ""), recipe, pin["unknown"]
                )
            )
        # Only an `.install` override's inputs: that is the run whose download this check dates.
        stem = resolution_model.override_stem(os.path.basename(pin["override_path"]))
        if stem.lower().endswith(".install") and pin.get("inputs"):
            tool["download_inputs"] = dict(pin["inputs"])


# The version-shaped part of whatever a provider resolved, so a name prefix cannot be read as a
# version component. Dotted digits only, which is what version_tuple can actually order.
NUMERIC_VERSION = re.compile(r"(\d+(?:\.\d+)+)")


def parse_upstream_version(output: str) -> str:
    """The upstream version out of a `--check` run's output, or "" if none ever resolved.

    The last match, not the first: release-notes prose arrives in the same pprinted dict as the
    version it belongs to and sorts ahead of it, so a changelog quoting a version cannot win. A
    leading `v` comes off for the same reason the build-info read strips one - the installed and
    upstream figures have to be comparable, and the providers disagree about the prefix.

    Any other leading text comes off too, and that is correctness rather than tidiness. jq tags
    its releases `jq-1.8.2` and a version provider hands that string over whole.
    `dtcommon.version_tuple` reads a non-numeric leading component as 0, so `jq-1.8.2` became
    `(0, 8, 2)`, an installed 1.7.1 compared *ahead* of it, and a tool a whole minor version
    stale reported as current. A false "current" is the failure mode this module exists to
    prevent, so only the version-shaped part of the string survives.
    """
    matches = UPSTREAM_VERSION.findall(output)
    if not matches:
        return ""
    return version_shaped(str(matches[-1]))


def version_shaped(version: str) -> str:
    """The dotted-digits part of a version, so a name prefix is not read as its first component:
    `go1.27.4` and `v20.20.2` are 1.27.4 and 20.20.2. A version with no dotted part is kept."""
    resolved = version.lstrip("v")
    shaped = NUMERIC_VERSION.search(resolved)
    return shaped.group(1) if shaped else resolved


def compare_currency(installed: str, upstream: str) -> str:
    """current, behind or unknown, ordered by dtcommon.version_tuple.

    Both sides are padded to a common length first, so 2.93 and 2.93.0 compare equal instead of
    the shorter one reading as behind. Installed *ahead* of upstream - a prerelease or a locally
    built binary - reports current, because there is nothing to update to.
    """
    if not installed or not upstream:
        return CURRENCY_UNKNOWN
    # A placeholder is not a version. `(devel)` reaches here verbatim now that the tables report
    # it, and version_tuple turns it into (0,) - which sorts below every release and reported a
    # locally built binary as behind forever.
    if not binary_version.release_shaped(installed) or not binary_version.release_shaped(upstream):
        return CURRENCY_UNKNOWN
    # The installed side is shaped as the upstream side is. Go's receipt records `go1.27.0`, which
    # version_tuple reads as (0, 27, 0), behind every 1.x upstream however current it is.
    if dtcommon.version_is_below(version_shaped(installed), version_shaped(upstream)):
        return CURRENCY_BEHIND
    return CURRENCY_CURRENT


def tool_currency(installed: str, upstream: str, tool: Mapping[str, Any]) -> str:
    """`compare_currency`, except that a version manager's tool is behind only within its line.

    nvm installs the newest of a release line (`nvm install 26`), so a figure from another line
    says what is newest at nodejs.org and nothing about the line the operator picked: 24.18.0
    against 26.14.0 is CURRENCY_OTHER_LINE, compared and reported, never behind.
    """
    currency = compare_currency(installed, upstream)
    # .get: pkg_receipts hands over package records, which no manager owns.
    spec = VERSION_MANAGERS.get(str(tool.get("owner") or ""))
    if currency != CURRENCY_BEHIND or spec is None or not spec["line_parts"]:
        return currency
    parts = spec["line_parts"]
    if version_shaped(installed).split(".")[:parts] != version_shaped(upstream).split(".")[:parts]:
        return CURRENCY_OTHER_LINE
    return currency


# Report wording per state. Only `behind` has a version, so the other two ignore the argument.
CURRENCY_NOTES = {
    CURRENCY_BEHIND: " behind {}",
    CURRENCY_CURRENT: " current",
    CURRENCY_UNKNOWN: " upstream unknown",
    CURRENCY_OS_OWNED: " provided by macOS",
    CURRENCY_OTHER_LINE: " on an older release line than upstream's newest, {}",
}


def os_bundled_copy(name: str, resolved: str, runner: Runner = dtcommon.run) -> str:
    """Where the OS ships this tool, or "" when it does not or when that copy is the tracked one.

    macOS has shipped `jq` at /usr/bin/jq since Sequoia, and `git` has been there for years. A
    tool the OS provides is Apple's to patch, so comparing your own earlier copy against a public
    release and calling the gap closable work misreads the situation twice over: the upstream
    release is not what the OS tracks, and installing over it changes nothing a shell resolves
    while your copy stays first on the path.

    The platform-binary check matters rather than the path alone, because /usr/local/bin is not
    the OS and anyone can put a file in /usr/bin.
    """
    for directory in SYSTEM_BINARY_DIRS:
        candidate = os.path.join(directory, name)
        if candidate == resolved or not os.path.isfile(candidate):
            continue
        if read_signing(candidate, runner) == SIGNING_APPLE_OS:
            return candidate
    return ""


def signing_for(paths: List[str], config: Dict[str, Any]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """({path: signing}, {path: signing identifier}) for many binaries at once, through the
    Security framework.

    `codesign -dv` answers this one binary at a time and answers in prose: 19ms per call and a
    marker string to look for, which is 1.6s across the 86 tools here and a text parse in the
    middle of a security decision. `downtimer-provenance` has read the same facts through
    `SecStaticCode` for app bundles since it existed - one process for every path on stdin,
    structured rows back - and a bare Mach-O binary is as valid a static code object as a
    bundle. The helper now reports the ad-hoc flag and the platform identifier too, which were
    the two answers only the text had.

    The signing identifier is what the publisher called the code - `com.scriptingosx.desktoppr`
    - and is read in the same pass; `receipt_refusal` tests a receipt's package against it. A
    path with no identifier read is absent from the second mapping, which refuses nothing.

    Falls back to the per-binary reader when the helper is absent, which is the dev tree that
    has only built `debug`, and returns empty mappings for an empty ask. The fallback is not
    a lesser answer - it is the same values by the slower route - so nothing downstream needs
    to know which one ran.
    """
    if not paths:
        return {}, {}
    helper = app_provenance.resolve_helper(config)
    if not helper:
        dtcommon.log("cli tools: provenance helper not found; reading signatures one by one")
        return read_signatures_one_by_one(paths)
    rows, error = app_provenance.run_helper(helper, list(paths))
    if error:
        dtcommon.log("cli tools: {}; reading signatures one by one".format(error))
        return read_signatures_one_by_one(paths)
    answers = {path: SIGNING_UNSIGNED for path in paths}
    identifiers: Dict[str, str] = {}
    unreported = 0
    for row in rows:
        reported = str(row.get("path", ""))
        if reported not in answers:
            continue
        answers[reported] = signing_from_provenance(row)
        if SIGNING_IDENTIFIER_KEY not in row:
            unreported += 1
        elif row[SIGNING_IDENTIFIER_KEY]:
            identifiers[reported] = str(row[SIGNING_IDENTIFIER_KEY])
    if unreported:
        # A helper built before it reported identifiers. Said, because every receipt then
        # stands untested, which is the behavior this check exists to replace.
        dtcommon.log(
            "cli tools: provenance helper reported no signing identifier for {}; their "
            "receipts are not tested against one".format(dtcommon.counted(unreported, "path"))
        )
    return answers, identifiers


# The helper row key `receipt_refusal` reads, and the codesign line the fallback reads it from.
SIGNING_IDENTIFIER_KEY = "signing_identifier"
CODESIGN_IDENTIFIER_PREFIX = "Identifier="


def read_signatures_one_by_one(paths: List[str]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """`signing_for`'s answer by the slower route, one `codesign` per path."""
    signatures: Dict[str, str] = {}
    identifiers: Dict[str, str] = {}
    for path in paths:
        signing, identifier = read_signing_identity(path)
        signatures[path] = signing
        if identifier:
            identifiers[path] = identifier
    return signatures, identifiers


def signing_from_provenance(row: Dict[str, Any]) -> str:
    """One helper row as the four values the inventory speaks.

    Order matters and mirrors the text reader it replaces: the platform identifier is checked
    before the Team ID, because Apple's system binaries have no Team ID at all and would
    otherwise read as unsigned - a binary the OS itself ships, indistinguishable from a blob
    somebody dropped in /usr/local.
    """
    if row.get("platform_binary"):
        return SIGNING_APPLE_OS
    team = str(row.get("team_identifier", "")).strip()
    if team:
        return team
    if row.get("adhoc"):
        return SIGNING_ADHOC
    return SIGNING_UNSIGNED


def read_signing(path: str, runner: Runner = dtcommon.run) -> str:
    """A Team ID, `apple-os`, `adhoc`, or `unsigned`. About 20ms per binary.

    Worth the subprocess because it is the only thing that distinguishes a vendor's build from
    everything else, and "everything else" is where a version comparison stops being
    apples-to-apples. It does **not** identify a local build: see SIGNING_ADHOC.
    """
    signing, _ = read_signing_identity(path, runner)
    return signing


def read_signing_identity(path: str, runner: Runner = dtcommon.run) -> Tuple[str, str]:
    """(`read_signing`'s answer, the signing identifier or ""), from one `codesign -dv`."""
    code, stdout, stderr = runner([CODESIGN, "-dv", path], SIGNING_TIMEOUT)
    del code  # codesign exits non-zero for an unsigned binary, which is an answer
    blob = stdout + stderr
    # The first `Identifier=` line; `TeamIdentifier=` does not start with it.
    identifier = next(
        (
            line[len(CODESIGN_IDENTIFIER_PREFIX) :].strip()
            for line in blob.splitlines()
            if line.startswith(CODESIGN_IDENTIFIER_PREFIX)
        ),
        "",
    )
    # Checked before the Team ID, because Apple's system identity deliberately has none and the
    # loop below would fall through to `unsigned` for a binary the OS itself ships.
    if PLATFORM_BINARY_MARKER in blob:
        return SIGNING_APPLE_OS, identifier
    for line in blob.splitlines():
        if line.startswith("TeamIdentifier=") and line.split("=", 1)[1].strip() not in (
            "",
            "not set",
        ):
            return line.split("=", 1)[1].strip(), identifier
    if "Signature=adhoc" in blob:
        return SIGNING_ADHOC, identifier
    return SIGNING_UNSIGNED, identifier


def publish(
    support_dir: str,
    tools: List[CliTool],
    search_path: Optional[List[str]] = None,
    orphans: Optional[List[Orphan]] = None,
    duplicates: Optional[List[PathDuplicate]] = None,
) -> None:
    """Write the inventory beside status.json, the way checks_git publishes its repo records.

    Resolutions read this rather than parsing the light's detail strings. A resolver that scrapes
    prose breaks the moment the prose is reworded, and the wording here has already changed twice.
    """
    # The resolved order goes with the tools, because "would installing change what runs" is a
    # question about positions and a consumer cannot answer it from a directory name alone.
    path = os.path.join(support_dir, INVENTORY_FILENAME)
    artifacts.publish_or_log(
        path,
        INVENTORY_SCHEMA,
        {
            "search_path": list(search_path or []),
            "tools": list(tools),
            "orphans": list(orphans or []),
            "search_path_duplicates": list(duplicates or []),
        },
        "cli tool inventory not published",
    )


def describe(tools: List[CliTool]) -> List[str]:
    """Details block: what was found, at what version, and whether a recipe exists."""
    if not tools:
        return ["cli tools: none of the tracked names are on the search path"]
    unversioned = [tool["name"] for tool in tools if not tool["version"]]
    behind = [tool["name"] for tool in tools if tool.get("currency") == CURRENCY_BEHIND]
    lines = [
        "cli tools: {} tracked and found, {} read without executing anything{}{}".format(
            len(tools),
            sum(1 for tool in tools if tool["version_source"] == SOURCE_BUILDINFO),
            ", {} version unknown".format(len(unversioned)) if unversioned else "",
            ", {} behind upstream".format(len(behind)) if behind else "",
        )
    ]
    for tool in sorted(tools, key=lambda item: item["name"]):
        # .get throughout: an entry from a run where no currency pass happened has neither key,
        # which is the normal offline case rather than an error.
        state = tool.get("currency", "")
        currency = CURRENCY_NOTES.get(state, "").format(tool.get("upstream_version", ""))
        if tool.get("upstream_refused"):
            # Said beside the figure it qualifies, so a kept answer never reads as this run's.
            currency += " ({}; {})".format(
                github_budget.carried_because(
                    str(tool["upstream_refused"]), GITHUB_RATE_LIMIT_NOTE
                ),
                "upstream as fetched " + str(tool["upstream_carried_from_utc"])
                if tool.get("upstream_carried_from_utc")
                else "no earlier figure to keep",
            )
        lines.append(
            "    {} {} [{}] {} {}{}{}{}{}".format(
                tool["name"],
                tool["version"] or "version unknown",
                tool["version_source"] or "no source",
                tool["path"],
                # The note replaces the recipe clause rather than joining it: for a refused
                # collision "no recipe in the org" is false - there is one, we declined it.
                "recipe {} ({})".format(tool["recipe"], ",".join(tool["recipe_types"][:4]))
                if tool["recipe"]
                else (tool.get("recipe_note") or "no recipe in the org"),
                # Only appended when a recipe *was* matched, i.e. the repo-not-added case.
                currency
                or (
                    " {}".format(tool["recipe_note"])
                    if tool["recipe"] and tool.get("recipe_note")
                    else ""
                ),
                # Appended, not substituted: the recipe is where an upstream version comes
                # from, the verb is what a human runs, and claude has both.
                # .get, like the currency fields above: an entry from an inventory written
                # before this field existed must still render rather than raise.
                " - self-updates via `{}`".format(tool.get("self_update", ""))
                if tool.get("self_update")
                else "",
                " - {}, so not verifiably the publisher's build".format(tool["signing"])
                if tool.get("signing") in (SIGNING_ADHOC, SIGNING_UNSIGNED)
                else "",
                # The OS ships this too, and Apple patches its copy. Stated because it changes
                # what the upstream comparison means rather than merely being interesting.
                " - the OS ships one at {}; yours is found first".format(tool["os_bundled_at"])
                if tool.get("os_bundled_at")
                else "",
            )
        )
    return lines
