"""The autopkg search index: which recipes exist anywhere, and which repo each lives in.

`autopkg list-recipes` only sees repos you have already added, which made the previous coverage
logic answer the wrong question — "is there a recipe in the 40 repos I happen to have" rather
than "is there a recipe at all, and what would it take to use it".

The index behind `autopkg search` answers the right one. It is a single public JSON document in
the autopkg/index repo, so it needs no GitHub token: autopkg itself falls back to the same raw
URL when the API is unavailable. Schema, verified against the live document:

    shortnames:   "<Base>.<type>"  -> [recipe identifier, ...]
    identifiers:  "<identifier>"   -> {"name": ..., "path": ..., "repo": "autopkg/<repo>"}

The type lives in the *shortname* key, not in the identifier. Deriving it from an identifier is
wrong: plenty of recipes are named by reverse-DNS identifier, so splitting the last dot segment
yields nonsense like a type of "apparency".
"""

import json
import os
import platform
import plistlib
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple, TypedDict

import artifacts
import child_usage
import dtcommon

# The unauthenticated source autopkg itself falls back to; no token, no API rate limit.
INDEX_RAW_URL = "https://raw.githubusercontent.com/autopkg/index/main/v1/index.json"
# autopkg's own cache, reused when fresh so we do not download a 4 MB document twice.
AUTOPKG_INDEX_CACHE = "~/Library/AutoPkg/Cache/search_index.json"
INDEX_MAX_AGE_SECONDS = 6 * 60 * 60
# On a low data connection (download_gate.py) a copy up to a day old is used: the index is 4.9 MB,
# and refetching it 3 or 4 times a day costs 15 to 20 MB that matching against a day-old copy saves.
LOW_DATA_INDEX_MAX_AGE_SECONDS = 24 * 60 * 60
# Freshness is read from a sentinel written on successful fetch, not from the cache file's
# mtime. mtime records when bytes were last written, which is a different question: os.replace()
# stamps a fresh time on possibly-old content, a restore resets it, and copying the file into
# the app bundle re-dates it wholesale. The sentinel records the fact we actually care about —
# that a fetch succeeded, when, and from where — so a URL change invalidates the cache too,
# which no mtime comparison can detect.
SENTINEL_SUFFIX = ".meta.json"
MAX_PARENT_DEPTH = 8
# How many distinct product names one parent chain may have before its children stop being
# treated as one product. Measured against the org index: of 5,988 chains, 5,388 have a single
# name and 270 have two - a rename (Paw and RapiAPI) or a per-architecture split (FFmpeg and
# FFmpeg-arm64). Three starts mixing release channels that install different software (Firefox
# and FirefoxESR), four mixes separate products outright (Affinity Designer, Photo and
# Publisher under one AffinitySuite download), and the tail is parameterized downloaders:
# `download.MSOfficeMacProduct` has 27 names, `pkg.appstore` 16.
FAMILY_NAME_LIMIT = 2
# Architecture qualifiers as they appear at the end of a shortname. Measured over the org index:
# 40 of 6,376 bases end in one of these and every one is a genuine per-architecture variant.
# `x64` is deliberately absent - `tmate-Linux64` ends with it and is not an architecture split.
ARM_SUFFIXES = ("arm64", "aarch64", "applesilicon", "silicon")
INTEL_SUFFIXES = ("amd64", "x8664", "appleintel", "intel")
# Native everywhere, so it is stripped for matching and never counted as a foreign build.
# Release channels are deliberately not here: `-Release` reduces `MeshLabPreRelease` to
# nonsense, and 63 of the 66 bases with one are already reachable by their indexed name.
NEUTRAL_SUFFIXES = ("universal",)
DEPRECATION_PROCESSOR = "DeprecationWarning"
RECIPE_REPO_PREFIX = "com.github.autopkg."
SENTINEL_SCHEMA = 1
CURL = "/usr/bin/curl"
INDEX_FETCH_TIMEOUT = 120
# The two core processors that put software on the disk. `InstallFromDMG` states what it copies
# and where; `Installer` hands autopkginstalld a pkg whose payload is not readable without
# expanding it. Matched by exact name, because a shared processor is `<recipe id>/<name>` and
# one called `.../Installer` is somebody else's code.
DMG_INSTALL_PROCESSOR = "InstallFromDMG"
PKG_INSTALL_PROCESSOR = "Installer"
# The processor whose `pkg_request.id` names the package a chain builds; see install_package.
PKG_CREATOR_PROCESSOR = "PkgCreator"
INSTALL_PROCESSORS = (DMG_INSTALL_PROCESSOR, PKG_INSTALL_PROCESSOR)
# The core processor that states what a chain's download is: the path it verifies and, in a
# `requirement`, the identifier that code must be signed as. See verified_product.
SIGNATURE_PROCESSOR = "CodeSignatureVerifier"
# The `identifier` clause of a code requirement, quoted or bare, as codesign's language writes it.
# Case-sensitive: `info[CFBundleIdentifier]` is a different clause and is not read.
REQUIREMENT_IDENTIFIER = re.compile(r'(?<![\w\[])identifier\s+(?:"([^"]+)"|([A-Za-z0-9][\w.\-]*))')
APP_BUNDLE_SUFFIX = ".app"
# What a chosen `.install` was found to install, against the bundle it was chosen for. Only
# `verified` is a claim that the recipe patches this bundle; `unverified` says nobody looked.
INSTALL_TARGET_VERIFIED = "verified"
INSTALL_TARGET_MISMATCH = "mismatch"
INSTALL_TARGET_UNVERIFIED = "unverified"
INSTALL_TARGETS = (INSTALL_TARGET_VERIFIED, INSTALL_TARGET_MISMATCH, INSTALL_TARGET_UNVERIFIED)
# autopkglib's own `RE_KEYREF`, so a reference is recognized exactly where autopkg substitutes.
VARIABLE_REFERENCE = re.compile(r"%(?P<key>[a-zA-Z_][a-zA-Z_0-9]*)%")
# The daemon is stdlib-only, so a YAML recipe is a file this module can name and not read.
YAML_SUFFIX = ".yaml"


class RecipeOption(TypedDict):
    """One recipe of one type for one app, and the repo it would come from."""

    identifier: str
    shortname: str
    recipe_type: str
    repo: str
    repo_configured: bool


class VerifiedProduct(TypedDict):
    """What a recipe chain's `CodeSignatureVerifier` steps say its product is: verified_product."""

    # The last component of each verified `input_path`, with the chain's Input substituted where
    # it sets the variables: `Xcodes.app`. Unsubstituted where it does not.
    items: List[str]
    # The identifier each step's `requirement` names, in step order; [] when none names one.
    identifiers: List[str]
    # Whether any verified item ends in `.app`, read from the item, never guessed.
    app_bundle: bool
    # Why the chain was not read in full, "" when it was.
    gap: str


def load_index(
    cache_path: str,
    retry_policy: Dict[str, Any],
    max_age_seconds: int = INDEX_MAX_AGE_SECONDS,
) -> Tuple[Optional[Dict[str, Any]], str, Optional[str]]:
    """(index, source, error). Prefers a fresh local copy over refetching.

    `max_age_seconds` is how old our copy may be before it is refetched:
    `LOW_DATA_INDEX_MAX_AGE_SECONDS` on a low data connection, else `INDEX_MAX_AGE_SECONDS`.

    Checked in order: autopkg's own cache, then our cache, then the network. We never write into
    autopkg's cache directory - that file belongs to autopkg, and our TTL is not its TTL.
    """
    autopkg_cache = os.path.expanduser(AUTOPKG_INDEX_CACHE)

    # Ours first now, because only ours has a sentinel. autopkg's copy is a fine fallback
    # but we cannot know when it was fetched — that is autopkg's business, and its TTL is not
    # ours — so it is used on its own terms rather than trusted as fresh.
    # The sentinel's age first, so an expired index is not decoded before its refetch: about
    # 10 ms a 4 MB index, and twice on a refetch that failed.
    stale, reason = sentinel_staleness(
        read_sentinel_file(cache_path), INDEX_RAW_URL, max_age_seconds
    )
    cached: Optional[Dict[str, Any]] = None
    decoded = False
    if not stale:
        # One open of the index, so the sentinel is compared with the index served
        # (`read_bound_index`).
        sentinel, cached = read_bound_index(cache_path)
        decoded = True
        stale, reason = sentinel_staleness(sentinel, INDEX_RAW_URL, max_age_seconds)
        if not stale and cached is not None:
            return cached, "downtimer cache, {}".format(reason), None
    if stale:
        dtcommon.log("recipe index: refetching ({})".format(reason))

    index, error = fetch_index(retry_policy)
    if error or index is None:
        # A copy of unknown age still answers "does a recipe exist" far better than nothing.
        # Ours is decoded at most once: the copy read above, when it was.
        stale_index = cached if decoded else read_index_file(cache_path)
        if stale_index is not None:
            return stale_index, "unverified downtimer cache", None
        stale_index = read_index_file(autopkg_cache)
        if stale_index is not None:
            return stale_index, "unverified autopkg cache", None
        return None, "none", error or "index unavailable"

    # Both renames inside one hold, on whichever thread this runs: a stop between them left the
    # new index under the old sentinel, read as fetched minutes ago.
    with child_usage.stop_signals_held():
        write_error, index_identity = write_index_file(cache_path, index)
        if write_error:
            dtcommon.log("recipe index not cached: " + write_error)
        else:
            sentinel_error = write_sentinel(cache_path, INDEX_RAW_URL, index, index_identity)
            if sentinel_error:
                # The old sentinel describes the index just replaced, so it goes: without one
                # the next run refetches. Wasteful, never wrong.
                dtcommon.log("recipe index sentinel not written: " + sentinel_error)
                try:
                    os.remove(sentinel_path(cache_path))
                except OSError as remove_error:
                    dtcommon.log("stale recipe index sentinel not removed: {}".format(remove_error))
    return index, INDEX_RAW_URL, None


def read_index_file(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "rb") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict) or "shortnames" not in loaded:
        return None
    return loaded


def sentinel_path(cache_path: str) -> str:
    return cache_path + SENTINEL_SUFFIX


def read_sentinel_file(cache_path: str) -> Optional[Dict[str, Any]]:
    """The sentinel as written, not yet compared with the index (`read_bound_index` does)."""
    try:
        with open(sentinel_path(cache_path), "rb") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def read_bound_index(
    cache_path: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """(the sentinel when it names the index read, the index), the index parsed from the same
    open its identity is taken of (`artifacts.read_bound_json`): a sentinel checked by path and
    an index read by path again could describe one file and serve another. The index is None
    when it does not read or has no `shortnames`."""
    sentinel = read_sentinel_file(cache_path)
    loaded, identity = artifacts.read_bound_json(cache_path)
    index = loaded if isinstance(loaded, dict) and "shortnames" in loaded else None
    if sentinel is None or not identity:
        return None, index
    return (sentinel if sentinel.get("index_identity") == identity else None), index


def read_sentinel(cache_path: str) -> Optional[Dict[str, Any]]:
    """The recorded fetch facts, or None if there is no sentinel, it is unreadable, or it does
    not describe the index on disk now (`index_identity`): a stop between the two renames left
    the old sentinel vouching for the new index."""
    try:
        with open(sentinel_path(cache_path), "rb") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(loaded, dict):
        return None
    identity = artifacts.file_identity(cache_path)
    return loaded if identity and loaded.get("index_identity") == identity else None


def write_sentinel(
    cache_path: str, source: str, index: Dict[str, Any], index_identity: List[int]
) -> Optional[str]:
    """Record a successful fetch. Written after the data file, never before. `index_identity` is
    the index this vouches for (`read_sentinel`), as `write_index_file` wrote it.

    Order matters: a sentinel without its data would claim freshness for a cache that does not
    exist, which is worse than no sentinel at all.
    """
    payload = {
        "schema": SENTINEL_SCHEMA,
        "fetched_utc": dtcommon.utc_stamp(),
        "fetched_epoch": int(time.time()),
        "source": source,
        "shortname_count": len(index.get("shortnames", {})),
        "identifier_count": len(index.get("identifiers", {})),
        # The index this describes (`read_sentinel`), from its own write: stat'ed afterwards,
        # an index another writer put there in between was the one it named.
        "index_identity": index_identity,
    }
    destination = sentinel_path(cache_path)
    return artifacts.write_json_atomically(destination, payload) or None


def is_stale(
    cache_path: str, expected_source: str = "", max_age_seconds: int = INDEX_MAX_AGE_SECONDS
) -> Tuple[bool, str]:
    """(stale, reason). No sentinel means unknown provenance, which is not the same as old.

    A cache someone dropped into place is not fresh merely because its mtime is recent, so an
    absent sentinel is treated as stale rather than trusted.
    """
    return sentinel_staleness(read_sentinel(cache_path), expected_source, max_age_seconds)


def sentinel_staleness(
    sentinel: Optional[Dict[str, Any]],
    expected_source: str = "",
    max_age_seconds: int = INDEX_MAX_AGE_SECONDS,
) -> Tuple[bool, str]:
    """`is_stale` for a sentinel already read: (stale, reason), None being no sentinel."""
    if sentinel is None:
        return True, "no fetch sentinel"
    fetched = sentinel.get("fetched_epoch")
    if not isinstance(fetched, int):
        return True, "sentinel has no usable timestamp"
    age = int(time.time()) - fetched
    if expected_source and str(sentinel.get("source", "")) != expected_source:
        # A configured URL change invalidates the cache no matter how recently it was written.
        return True, "cached from {}, now configured for {}".format(
            sentinel.get("source"), expected_source
        )
    if age < 0:
        # A clock set back since: the age is unknown, not fresh (`checks_apple.cache_is_stale`).
        return True, "sentinel dated in the future"
    if age > max_age_seconds:
        return True, "fetched {}h ago".format(age // 3600)
    return False, "fetched {}m ago".format(age // 60)


def fetch_index(
    retry_policy: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    def attempt() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        code, stdout, stderr = dtcommon.run(
            [CURL, "-q", "-sfL", "--max-time", "90", INDEX_RAW_URL], timeout=INDEX_FETCH_TIMEOUT
        )
        if code != 0:
            return None, "curl {}: {}".format(code, stderr.strip()[:120])
        try:
            loaded = json.loads(stdout)
        except ValueError as decode_error:
            return None, "index was not valid JSON: {}".format(decode_error)
        if not isinstance(loaded, dict) or "shortnames" not in loaded:
            return None, "index JSON lacked a shortnames map"
        return loaded, None

    return dtcommon.retry_with_backoff("autopkg-index", attempt, retry_policy)


def write_index_file(cache_path: str, index: Dict[str, Any]) -> Tuple[Optional[str], List[int]]:
    """(error, the `file_identity` of the index this wrote). Replaced whole or not at all, so a
    failed write keeps the old index beside its sentinel."""
    parent = os.path.dirname(cache_path)
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as directory_error:
        return "{}: {}".format(cache_path, directory_error), []
    landed: List[int] = []
    error = artifacts.write_json_atomically(cache_path, index, compact=True, landed=landed)
    return error or None, landed


def chain_roots(identifiers: Dict[str, Any]) -> Dict[str, str]:
    """identifier -> the identifier at the top of its `ParentRecipe` chain.

    A recipe family is a chain, not a string. `com.github.almenscorner.intune.RapiAPI` parents
    onto `com.github.jaharmi.download.Paw`, which is the only available evidence that an app
    installed as RapidAPI and an `.install` recipe published as Paw are one product. No
    comparison of the two names can find that; the index's `parent` field states it outright.

    The walk stops at the topmost identifier it can *name*, whether or not the index lists it:
    the index lists `com.github.jaharmi.install.Secretive` and not the download it parents
    onto, and grouping children under a parent nobody indexed still groups them together.

    Bounded by `MAX_PARENT_DEPTH` and by a per-walk seen set, because a malformed index can
    describe a cycle and this runs over every identifier in a 4 MB document.
    """
    roots: Dict[str, str] = {}
    for start in identifiers:
        if start in roots:
            continue
        walked: List[str] = []
        current, depth = start, 0
        while depth < MAX_PARENT_DEPTH and current not in roots:
            walked.append(current)
            parent = str((identifiers.get(current) or {}).get("parent") or "")
            if not parent or parent in walked:
                break
            current, depth = parent, depth + 1
        root = roots.get(current, current)
        for identifier in walked:
            roots[identifier] = root
    return roots


def build_lookup(
    index: Dict[str, Any], configured_repos: List[str]
) -> Dict[str, Dict[str, List[RecipeOption]]]:
    """normalized key -> recipe type -> options, across every repo in the org.

    Three different things name one product, and a matcher that knows only one of them reports
    coverage gaps that are not gaps:

    - the **shortname base**, which is what the recipe file is called (`FFmpeg-arm64`);
    - the recipe's **name**, which is what the index says the product is (`FFmpeg`);
    - the **chain**, which is the only evidence that two unlike names are one product.

    All three are keys. `autopkg` reaches `AutoPkg-Release.install` because that recipe's name
    is AutoPkg; an app installed as `RapidAPI` reaches `Paw.install` because an intune recipe
    named RapiAPI parents onto Paw's download.

    Chain reach is capped at `FAMILY_NAME_LIMIT` distinct names per chain, because a root
    serving many names is a parameterized downloader rather than a product and merging its
    children would offer Excel's recipes for Teams. Over the cap, each recipe still keys itself
    by its own base and name.
    """
    identifiers = index.get("identifiers", {})
    configured = {name.lower() for name in configured_repos}
    # The type lives in the shortname key, never in the identifier: plenty of recipes are named
    # by reverse-DNS identifier, so splitting the last dot segment yields a type of "apparency".
    labels: Dict[str, Tuple[str, str]] = {}
    for shortname, recipe_ids in index.get("shortnames", {}).items():
        if "." not in shortname or not isinstance(recipe_ids, list):
            continue
        base, recipe_type = shortname.rsplit(".", 1)
        for recipe_id in recipe_ids:
            labels[str(recipe_id)] = (base, recipe_type.lower())

    roots = chain_roots(identifiers)
    families: Dict[str, List[str]] = {}
    for recipe_id in sorted(set(labels) | set(identifiers)):
        families.setdefault(roots.get(recipe_id, recipe_id), []).append(recipe_id)

    lookup: Dict[str, Dict[str, List[RecipeOption]]] = {}
    for members in families.values():
        own_keys = {recipe_id: member_keys(recipe_id, identifiers, labels) for recipe_id in members}
        names = {normalize(str((identifiers.get(one) or {}).get("name") or "")) for one in members}
        names.discard("")
        shared: Set[str] = set()
        if len(names) <= FAMILY_NAME_LIMIT:
            shared = set().union(*own_keys.values()) if own_keys else set()
        for recipe_id in members:
            base, recipe_type = labels.get(recipe_id, ("", ""))
            if not recipe_type:
                continue  # a parent named only by its children; it contributes keys, not types
            repo = str((identifiers.get(recipe_id) or {}).get("repo", "")).split("/")[-1]
            option: RecipeOption = {
                "identifier": str(recipe_id),
                "shortname": base,
                "recipe_type": recipe_type,
                "repo": repo,
                "repo_configured": repo.lower() in configured,
            }
            for key in shared or own_keys[recipe_id]:
                lookup.setdefault(key, {}).setdefault(recipe_type, []).append(option)

    # A recipe found under its own base outranks one reached by name or through the chain, so a
    # consumer taking the first option still gets the recipe that is called what it asked for.
    # Only where the base match has nothing of that type does a chain sibling get offered, and
    # among siblings a build for this machine's architecture comes before a foreign one.
    machine = platform.machine()
    for key, by_type in lookup.items():
        for options in by_type.values():
            options.sort(
                key=lambda option: (
                    normalize(option["shortname"]) != key,
                    wrong_architecture(option["shortname"], machine),
                )
            )
    return lookup


def wrong_architecture(shortname: str, machine: str) -> bool:
    """True when a shortname names an architecture this machine is not.

    `FFmpeg-arm64` and `FFmpeg-amd64` are one product published twice, and nothing but the name
    tells them apart. Installing the Intel one on Apple Silicon puts a binary that needs Rosetta
    over a native one, which is worse than the gap it closes, so a foreign build sorts last
    rather than winning on alphabetical order.

    Suffix matching rather than substring: `IntelliJIDEA` contains "intel" and is not an Intel
    build, while `JQAppleIntel` and `MicrosoftOpenJDK17Intel` have no delimiter and are. A
    shortname that is *only* the token is excluded, which is what keeps the app named Silicon
    from being read as an architecture.
    """
    collapsed = normalize(shortname)

    def qualified(tokens: Tuple[str, ...]) -> bool:
        return any(collapsed.endswith(token) and collapsed != token for token in tokens)

    if qualified(ARM_SUFFIXES if machine == "arm64" else INTEL_SUFFIXES):
        return False
    return qualified(INTEL_SUFFIXES if machine == "arm64" else ARM_SUFFIXES)


def member_keys(
    recipe_id: str, identifiers: Dict[str, Any], labels: Dict[str, Tuple[str, str]]
) -> Set[str]:
    """What one recipe can be found under: its shortname base, its indexed name, and either of
    those with an architecture qualifier removed.

    The strip is the only route to `MicrosoftOpenJDK17Intel` from `MicrosoftOpenJDK17`: eleven
    of the index's 42 architecture-qualified bases publish under no unqualified name at all, so
    nothing else in the document says which product they are a build of.
    """
    entry = identifiers.get(recipe_id) or {}
    base = labels.get(recipe_id, ("", ""))[0]
    keys = {normalize(text) for text in (base, str(entry.get("name") or "")) if normalize(text)}
    return keys | {without_architecture(key) for key in keys} - {""}


def without_architecture(key: str) -> str:
    """`key` with a trailing architecture qualifier removed, "" when it has none.

    Longest token first, so `JQAppleIntel` reduces to `jq` rather than to `jqapple`.
    """
    for token in sorted(ARM_SUFFIXES + INTEL_SUFFIXES + NEUTRAL_SUFFIXES, key=len, reverse=True):
        if key.endswith(token) and key != token:
            return key[: -len(token)]
    return ""


def deprecated_reason(
    identifier: str, index: Dict[str, Any], repo_root: str, depth: int = 0, repo_dir: str = ""
) -> str:
    """Which recipe in this chain has a DeprecationWarning, and what it says. "" if none.

    A deprecated `.install` is not a reachable install path: `autopkg make-override` refuses it
    outright, so an app whose only option is deprecated is not "one command away" however much
    the recipe exists - decision 43.

    The chain is followed through each recipe's own `ParentRecipe`, which is authoritative, and
    each identifier is resolved to a file by index lookup first and a bounded scan of the
    child's repo second. The scan exists because **the org index is incomplete**: it lists
    `com.github.jaharmi.install.Secretive` and four siblings but not the
    `com.github.jaharmi.download.Secretive` those parent onto, so an index-only walk dead-ends
    on the exact case this function was written for.
    """
    if depth > MAX_PARENT_DEPTH or not identifier:
        return ""
    local = index_path(identifier, index, repo_root) or repo_scan_path(identifier, repo_dir)
    if not local:
        return ""
    try:
        with open(local, "rb") as handle:
            recipe = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        # An unreadable or YAML recipe is reported as not-deprecated. Absence of proof is not
        # proof: a parse gap must not silently demote a recipe that works.
        return ""
    if not isinstance(recipe, dict):
        return ""
    for step in recipe.get("Process") or []:
        if isinstance(step, dict) and step.get("Processor") == DEPRECATION_PROCESSOR:
            message = (step.get("Arguments") or {}).get("warning_message", "")
            return str(message) or "marked deprecated by {}".format(os.path.basename(local))
    parent = recipe.get("ParentRecipe")
    if not parent:
        return ""
    return deprecated_reason(str(parent), index, repo_root, depth + 1, os.path.dirname(local))


def index_path(identifier: str, index: Dict[str, Any], repo_root: str) -> str:
    """The local file for an indexed identifier, or "" when the index does not know it."""
    entry = index.get("identifiers", {}).get(identifier)
    if not isinstance(entry, dict):
        return ""
    checkout = "{}{}".format(RECIPE_REPO_PREFIX, str(entry.get("repo", "")).split("/")[-1])
    candidate = os.path.join(repo_root, checkout, str(entry.get("path", "")))
    return candidate if os.path.isfile(candidate) else ""


def repo_scan_path(identifier: str, repo_dir: str) -> str:
    """Find an identifier by reading the recipes beside its child. "" if absent or unscannable.

    One directory, not the whole of RecipeRepos: a parent almost always ships alongside its
    children, and an unbounded scan of every repo would cost more than this whole check.
    """
    if not repo_dir or not os.path.isdir(repo_dir):
        return ""
    for name in sorted(os.listdir(repo_dir)):
        if not name.endswith(".recipe"):
            continue
        candidate = os.path.join(repo_dir, name)
        try:
            with open(candidate, "rb") as handle:
                recipe = plistlib.load(handle)
        except dtcommon.PLIST_READ_ERRORS:
            continue
        if isinstance(recipe, dict) and recipe.get("Identifier") == identifier:
            return candidate
    return ""


def install_target(
    identifier: str,
    index: Dict[str, Any],
    repo_root: str,
    app_path: str,
    override_path: str = "",
) -> Tuple[str, str]:
    """(verdict, note): whether running this `.install` would replace the bundle at `app_path`.

    A name match chooses a recipe; only the recipe's install step says what it installs.
    `PyCharm.install` is reached from an app called PyCharm and copies `PyCharm CE.app` into
    /Applications, so accepting it for `~/Applications/PyCharm.app` hands over a command that adds
    a second app and leaves the installed one as it was.

    The chain is assembled the way autopkg's `load_recipe` assembles it: every recipe's Process,
    and Input merged from the top of the chain down so a child's value wins, with an override's
    Input over all of it. An override naming a parent is walked from that parent, because that is
    the chain `autopkg run` runs. The note is phrased to follow the recipe's name.

    A link missing above an install step that was read does not demote a mismatch. What a step
    copies is written in the step, and a parent's Input only fills a variable no child sets.
    """
    override_input: Optional[Dict[str, Any]] = {}
    override_unread = ""
    start = identifier
    if override_path:
        override, unread = read_recipe(override_path)
        if override is None:
            # Unknown rather than empty: an override may set the very variable a target reads.
            override_input = None
            override_unread = "its override {} was not read ({})".format(
                os.path.basename(override_path), unread
            )
        else:
            override_input = mapping(override.get("Input"))
            start = str(override.get("ParentRecipe") or override.get("Recipe") or identifier)
    chain, gap = recipe_chain(start, index, repo_root)
    # Top of the chain first, the order autopkg extends Process and merges Input in.
    steps = [
        step
        for recipe in reversed(chain)
        for step in recipe.get("Process") or []
        if isinstance(step, dict) and step.get("Processor") in INSTALL_PROCESSORS
    ]
    if not steps:
        if gap:
            return (
                INSTALL_TARGET_UNVERIFIED,
                "was not checked: no install step was reached, because " + gap,
            )
        return INSTALL_TARGET_UNVERIFIED, "was not checked: its chain has no {} or {} step".format(
            DMG_INSTALL_PROCESSOR, PKG_INSTALL_PROCESSOR
        )
    inputs: Dict[str, Any] = {}
    for recipe in reversed(chain):
        inputs.update(mapping(recipe.get("Input")))
    inputs.update(override_input or {})
    targets, unchecked = step_targets(steps, inputs, override_unread)
    installed = os.path.expanduser(app_path.rstrip(os.sep))
    installed_name = os.path.basename(installed)
    installed_dir = os.path.dirname(installed)
    for directory, name in targets:
        if same_path(os.path.join(directory, name), installed):
            return INSTALL_TARGET_VERIFIED, "copies {} into {}, where this bundle is".format(
                name, shown_directory(directory)
            )
    if unchecked:
        # A gap is named too: a parent that was not read could set a variable a step reads.
        # dict.fromkeys de-duplicates while keeping first-seen order.
        return INSTALL_TARGET_UNVERIFIED, "was not checked: " + "; ".join(
            dict.fromkeys(unchecked + ([gap] if gap else []))
        )
    differences = {
        target_difference(directory, name, installed_dir, installed_name)
        for directory, name in targets
    }
    return INSTALL_TARGET_MISMATCH, "copies {}, not {} into {}: {}".format(
        " and ".join(
            "{} into {}".format(name, shown_directory(directory)) for directory, name in targets
        ),
        installed_name,
        installed_dir,
        " or ".join(sorted(differences)),
    )


def install_package(
    identifier: str,
    index: Dict[str, Any],
    repo_root: str,
    package_id: str,
    override_path: str = "",
) -> Tuple[str, str]:
    """(verdict, note): whether running this `.install` would write the receipt `package_id`.

    `install_target` asked for a package. The id is read from the chain's `PkgCreator`
    `pkg_request`, the only place a recipe states the package it builds; a chain that downloads
    a vendor's pkg states none, and reading that pkg's id would take the download a `--check`
    never makes, so it stays unverified. Measured 2026-12-12 over this Mac's recipe repos: 164
    of 1,556 plist `.install` chains build with `PkgCreator`, 127 with an id that resolves.
    """
    override_input: Dict[str, Any] = {}
    start = identifier
    if override_path:
        override, unread = read_recipe(override_path)
        if override is None:
            return (
                INSTALL_TARGET_UNVERIFIED,
                "was not checked: its override {} was not read ({})".format(
                    os.path.basename(override_path), unread
                ),
            )
        override_input = mapping(override.get("Input"))
        start = str(override.get("ParentRecipe") or override.get("Recipe") or identifier)
    chain, gap = recipe_chain(start, index, repo_root)
    inputs: Dict[str, Any] = {}
    for recipe in reversed(chain):
        inputs.update(mapping(recipe.get("Input")))
    inputs.update(override_input)
    # A list comprehension over every PkgCreator step in the chain, top first.
    builds = [
        step
        for recipe in reversed(chain)
        for step in recipe.get("Process") or []
        if isinstance(step, dict) and step.get("Processor") == PKG_CREATOR_PROCESSOR
    ]
    if not builds:
        reason = gap or (
            "its chain builds no package with {}, so the pkg it installs is the vendor's, "
            "whose id is not read".format(PKG_CREATOR_PROCESSOR)
        )
        return INSTALL_TARGET_UNVERIFIED, "was not checked: " + reason
    built: List[str] = []
    for step in builds:
        # PkgCreator reads its environment too, so a pkg_request set in Input is an argument.
        arguments = mapping(step.get("Arguments"))
        request = mapping(arguments.get("pkg_request", inputs.get("pkg_request")))
        built_id, missing = substitute(request.get("id"), inputs)
        if missing or not built_id:
            return INSTALL_TARGET_UNVERIFIED, "was not checked: its {} id {}".format(
                PKG_CREATOR_PROCESSOR,
                "reads %{}%, which no Input in its chain sets".format(missing)
                if missing
                else "is not set",
            )
        built.append(built_id)
    if package_id in built:
        return INSTALL_TARGET_VERIFIED, "builds {}, the package on record".format(package_id)
    return INSTALL_TARGET_MISMATCH, "builds {}, not {}".format(" and ".join(built), package_id)


def verified_product(identifier: str, index: Dict[str, Any], repo_root: str) -> VerifiedProduct:
    """What the chain's `CodeSignatureVerifier` steps verify: the item and its signing identifier.

    A chain's signature check is the one place a recipe states what its download *is*, in the
    terms a binary on the disk can be held to. `XcodesApp.download` verifies
    `%RECIPE_CACHE_DIR%/%NAME%/Xcodes.app` with `identifier "com.xcodesorg.xcodesapp"`, which is
    how the command-line `xcodes`, signed `com.xcodesorg.xcodes`, is told apart from it although
    the recipe's NAME, `Xcodes`, normalizes to the tool's own name.

    Only the item's last component is substituted, because `RECIPE_CACHE_DIR` and `pathname` are
    set by autopkg at run time and never in Input. The `.app` test reads that component as the
    step writes it or as Input fills it; a variable nothing in the chain sets leaves it as
    written, so `%APP%` is never guessed to be a bundle.
    """
    chain, gap = recipe_chain(identifier, index, repo_root)
    inputs: Dict[str, Any] = {}
    for recipe in reversed(chain):
        inputs.update(mapping(recipe.get("Input")))
    items: List[str] = []
    identifiers: List[str] = []
    # Top of the chain first, the order autopkg runs the steps in.
    steps = [
        step
        for recipe in reversed(chain)
        for step in recipe.get("Process") or []
        if isinstance(step, dict) and step.get("Processor") == SIGNATURE_PROCESSOR
    ]
    for step in steps:
        arguments = mapping(step.get("Arguments"))
        raw_path = str(arguments.get("input_path", inputs.get("input_path")) or "")
        raw_item = os.path.basename(raw_path.rstrip(os.sep))
        item, missing = substitute(raw_item, inputs)
        if raw_item:
            items.append(raw_item if missing else item)
        requirement = str(arguments.get("requirement", inputs.get("requirement")) or "")
        for match in REQUIREMENT_IDENTIFIER.finditer(requirement):
            identifiers.append(match.group(1) or match.group(2))
    return {
        "items": items,
        "identifiers": identifiers,
        "app_bundle": any(item.endswith(APP_BUNDLE_SUFFIX) for item in items),
        "gap": gap,
    }


def read_recipe(path: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """(the recipe, "") or (None, why it was not read). A YAML file is named, never guessed at."""
    if path.endswith(YAML_SUFFIX):
        return None, "YAML, which this stdlib-only daemon does not parse"
    try:
        with open(path, "rb") as handle:
            recipe = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as read_error:
        return None, "{}: {}".format(type(read_error).__name__, read_error)
    if not isinstance(recipe, dict):
        return None, "its root is a {}, not a dict".format(type(recipe).__name__)
    return recipe, ""


def mapping(value: Any) -> Dict[str, Any]:
    """`value` when a recipe has a dictionary there, else an empty one."""
    return value if isinstance(value, dict) else {}


def recipe_chain(
    identifier: str, index: Dict[str, Any], repo_root: str
) -> Tuple[List[Dict[str, Any]], str]:
    """The recipe and its parents, child first, and why the walk stopped short ("" if it did not).

    Each identifier is resolved as `deprecated_reason` resolves one, the index first and the
    child's own directory second, because the index omits parents that are on disk.
    """
    chain: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    current, repo_dir = identifier, ""
    while current:
        if current in seen:
            return chain, "its chain loops back to {}".format(current)
        if len(chain) >= MAX_PARENT_DEPTH:
            return chain, "its chain is deeper than {} recipes".format(MAX_PARENT_DEPTH)
        seen.add(current)
        local = index_path(current, index, repo_root) or repo_scan_path(current, repo_dir)
        if not local:
            if not chain:
                return chain, "{} is not on disk under {}".format(current, repo_root or "(none)")
            # What was searched, because a YAML parent beside its child is not among it.
            return chain, (
                "parent {} is in neither the index nor the plist recipes beside its child".format(
                    current
                )
            )
        recipe, unread = read_recipe(local)
        if recipe is None:
            return chain, "{} was not read ({})".format(os.path.basename(local), unread)
        chain.append(recipe)
        current = str(recipe.get("ParentRecipe") or "")
        repo_dir = os.path.dirname(local)
    return chain, ""


# A YAML recipe's processor and parent, read by line because the daemon cannot parse YAML: every
# step names its processor as a `Processor:` key, and the parent is a top-level key. Enough to
# list what a recipe would run, which is all `core_only_chain` asks; never read for arguments.
YAML_PROCESSOR = re.compile(r"""^\s*(?:-\s*)?Processor:\s*["']?([^"'\s#]+)""", re.MULTILINE)
YAML_PARENT = re.compile(r"""^ParentRecipe:\s*["']?([^"'\s#]+)""", re.MULTILINE)


def core_processors(autopkg: str) -> Set[str]:
    """The processors autopkg itself ships, from the `autopkglib` beside the resolved executable.

    Read from the install rather than listed here, so a processor added or removed in an autopkg
    release is counted as that release has it. Empty when the directory cannot be listed, which
    refuses every recipe rather than trusting one.
    """
    library = os.path.join(os.path.dirname(os.path.realpath(autopkg)), "autopkglib")
    try:
        names = os.listdir(library)
    except OSError:
        return set()
    # A set comprehension of module names that are processor classes: CamelCase `.py` files.
    return {name[:-3] for name in names if name.endswith(".py") and name[:1].isupper()}


def recipe_processors(path: str) -> Tuple[List[str], str, str]:
    """(the processors a recipe file runs, its ParentRecipe, why it was not read or "")."""
    if path.endswith(YAML_SUFFIX):
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as read_error:
            return [], "", "{}: {}".format(type(read_error).__name__, read_error)
        parent = YAML_PARENT.search(text)
        return YAML_PROCESSOR.findall(text), parent.group(1) if parent else "", ""
    recipe, unread = read_recipe(path)
    if recipe is None:
        return [], "", unread
    process = recipe.get("Process")
    steps: List[Any] = process if isinstance(process, list) else []
    # A list comprehension of each step's processor name, skipping malformed steps.
    names = [str(step.get("Processor", "")) for step in steps if isinstance(step, dict)]
    return names, str(recipe.get("ParentRecipe") or ""), ""


def core_only_chain(identifier: str, index: Dict[str, Any], repo_root: str, core: Set[str]) -> str:
    """ "" when the recipe and every parent run only autopkg's own processors, else why not.

    A recipe no override vouches for has no trust record, so the only code it may run here is
    code autopkg itself ships: a shared processor is `<recipe id>/<name>`, and a bare name not in
    `core` is a processor file beside the recipe. Either refuses the recipe.
    """
    if not core:
        return "autopkg's own processors could not be listed"
    current = identifier
    seen: Set[str] = set()
    while current:
        if current in seen or len(seen) >= MAX_PARENT_DEPTH:
            return "its chain loops or is deeper than {} recipes".format(MAX_PARENT_DEPTH)
        seen.add(current)
        local = index_path(current, index, repo_root)
        if not local:
            return "{} is not on disk under {}".format(current, repo_root or "(none)")
        names, parent, unread = recipe_processors(local)
        if unread:
            return "{} was not read ({})".format(os.path.basename(local), unread)
        if not names and not parent:
            return "{} names no processor".format(os.path.basename(local))
        foreign = sorted({name for name in names if name not in core})
        if foreign:
            return "{} runs {}, which autopkg does not ship".format(
                os.path.basename(local), ", ".join(foreign)
            )
        current = parent
    return ""


def step_targets(
    steps: List[Dict[str, Any]], inputs: Dict[str, Any], override_unread: str
) -> Tuple[List[Tuple[str, str]], List[str]]:
    """((directory, bundle name) for each item a step copies, why any target could not be read).

    The name is `destination_item` when an item renames on copy, else the basename of
    `source_item` - autopkginstalld's itemcopier composes the destination exactly so.
    """
    targets: List[Tuple[str, str]] = []
    unchecked: List[str] = []
    for step in steps:
        if step.get("Processor") == PKG_INSTALL_PROCESSOR:
            unchecked.append("it installs a pkg, whose payload is not read")
            continue
        # InstallFromDMG reads its environment, so a list set in Input works as an argument.
        items = mapping(step.get("Arguments")).get("items_to_copy", inputs.get("items_to_copy"))
        if not isinstance(items, list) or not items:
            unchecked.append("its {} step names no items_to_copy".format(DMG_INSTALL_PROCESSOR))
            continue
        for copied in items:
            item = mapping(copied)
            raw_directory = item.get("destination_path")
            raw_name = item.get("destination_item") or item.get("source_item")
            reference = VARIABLE_REFERENCE.search("{}{}".format(raw_directory, raw_name))
            if reference and override_unread:
                unchecked.append(
                    "its target reads %{}%, and {}".format(reference.group("key"), override_unread)
                )
                continue
            directory, missing = substitute(raw_directory, inputs)
            name, missing_name = substitute(raw_name, inputs)
            if missing or missing_name:
                unchecked.append(
                    "its target reads %{}%, which no Input in its chain sets".format(
                        missing or missing_name
                    )
                )
                continue
            if not os.path.isabs(directory):
                # itemcopier refuses a relative destination_path, and `~` is one: the daemon
                # doing the copy runs as root, so there is no user's home for it to mean.
                unchecked.append(
                    "its destination_path {} is not absolute, which autopkginstalld refuses".format(
                        directory or "(empty)"
                    )
                )
                continue
            name = os.path.basename(name.rstrip(os.sep))
            if not name:
                unchecked.append("an items_to_copy entry names no item")
                continue
            targets.append((directory, name))
    return targets, unchecked


def substitute(value: Any, inputs: Dict[str, Any]) -> Tuple[str, str]:
    """(`value` with each %VAR% filled from `inputs`, the first variable none of them sets).

    Repeated until nothing changes, because autopkg substitutes Input values into each other
    before any processor reads them: an item named `%NAME%.app` whose NAME is `%PRODUCT% CE`.
    A value is rendered as autopkg's `getdata` renders it, None and False as the empty string.
    """
    text = "" if value is None else str(value)
    for _ in range(MAX_PARENT_DEPTH):
        keys = [match.group("key") for match in VARIABLE_REFERENCE.finditer(text)]
        missing = [key for key in keys if key not in inputs]
        if missing:
            return text, missing[0]
        if not keys:
            return text, ""
        text = VARIABLE_REFERENCE.sub(
            # The lambda renders one matched reference from `inputs`, as getdata does.
            lambda match: rendered(inputs[match.group("key")]),
            text,
        )
    leftover = VARIABLE_REFERENCE.search(text)
    return text, leftover.group("key") if leftover else ""


def rendered(value: Any) -> str:
    return "" if value is None or value is False else str(value)


def same_path(first: str, second: str) -> bool:
    """Whether two paths name one file: resolved alike, or one inode where both exist.

    The inode check is what a case-insensitive volume needs, where `pycharm.app` and
    `PyCharm.app` are one bundle and `realpath` leaves the spelling as it was given.
    """
    if os.path.realpath(first) == os.path.realpath(second):
        return True
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def target_difference(directory: str, name: str, installed_dir: str, installed_name: str) -> str:
    """Which half of an install target differs from the bundle on disk, said in words."""
    different_name = name != installed_name
    different_location = not same_path(directory, installed_dir)
    if different_name and different_location:
        return "a different bundle name and a different location"
    if different_name:
        return "a different bundle name"
    return "a different location"


def shown_directory(directory: str) -> str:
    """A destination as a reader would type it: `/Applications/` and `/Applications` are one."""
    return directory.rstrip(os.sep) or os.sep


def normalize(name: str) -> str:
    """Shared with checks_autopkg so app names and shortnames collapse the same way."""
    return re.sub(r"[^a-z0-9]+", "", name.lower())
