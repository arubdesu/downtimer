"""When downtimer first saw each release, keyed on the recipe, the version and the bytes.

The cooldown's clock (decision *A release's cooldown counts from when downtimer first saw it*).
Each light 3 run, before the private cache is pruned, every download a recipe check or a CLI
upstream ask left is hashed and recorded in `release-first-seen.json` under its recipe identifier
(the cache folder the check ran in), its version and its sha256. A version recorded once keeps
its first sighting; the same version under a new sha256 restarts the clock and is reported,
because bytes changing under an unchanged version number is the event a cooldown exists to
catch. A recipe with no record yet is seeded from its newest download's mtime, once: copying or
rewriting a file leaves its mtime where it was or moves it later, so a seed is never earlier
than the release. After that the record is the only source, never an mtime (decision *Cache
freshness comes from a sentinel, not mtime*). No vendor date is recorded.

A release an update service names (`self_updaters.CURATED_FEEDS`) has no download, so it is
recorded by version alone (`observe_version`) under `update-service/<bundle id>`: a `/` can never be
in a recipe identifier's cache folder name, so the two kinds of key cannot collide. Its sha256 is
"", its first sighting the first run whose service named it, with no seed, since there is no file
to date, unless the app's own recipe record already names that version, whose sighting is then
the earlier one (decision *A release an update service names follows the same cooldown as a
recipe's*).

A file is hashed only when its device, inode, size or mtime differ from the ones recorded for
that release, so an unchanged download costs one `stat`. A stand-in the prune left holds no
bytes and is never hashed: the release it stands for was hashed on the run that downloaded it.

Kept copies: with the cooldown on, each recorded download is cloned (`clones.clone_new`, the
APFS clone T50 uses) to `kept-releases/<recipe>/<sha256>/<file name>` beside the artifact, which
costs no space until autopkg replaces the original. A kept copy is what a blocking row's
`autopkg run --pkg` hands over when the release that cooled is not the newest. Kept copies are
removed once no hold needs them, and all of them with the cooldown off.
"""

import datetime
import hashlib
import os
import shutil
from typing import Any, Dict, List, Optional, Set, Tuple, TypedDict, cast

import artifacts
import clones
import download_versions
import dtcommon

FILENAME = "release-first-seen.json"
SCHEMA = 1
KEPT_DIRNAME = "kept-releases"
# The key of an update service's releases; "/" is never in a cache folder's name.
SERVICE_KEY_PREFIX = "update-service/"
# Enough releases for a median interval that follows a change in an app's cadence.
HISTORY_KEPT = 12
HASH_CHUNK = 1024 * 1024


class Release(TypedDict):
    """One version of one recipe's download, as downtimer first saw it."""

    version: str
    sha256: str
    # The clock: the first sighting of these bytes under this version.
    first_seen_utc: str
    # The first sighting of the version under any bytes, which the release history reads.
    version_first_seen_utc: str
    file: str
    # "<device>:<inode>:<size>:<mtime ns>" of the file last hashed, so an unchanged one is not.
    identity: str
    # True when first_seen_utc is the download's mtime from the run that seeded the recipe.
    seeded: bool
    # The sha256 these bytes replaced under the same version, and when; "" when none did.
    restarted_from_sha256: str
    restarted_utc: str
    # The kept copy's path, "" when none is kept.
    kept: str


class RecipeRecord(TypedDict):
    """One recipe's releases, and its blocks for the gap between them."""

    releases: List[Release]
    # When the last block started, "" before the first.
    block_started_utc: str
    # Whether a block is open now: started and not yet installed.
    blocking: bool


class Observation(TypedDict):
    """A download a check left this run, and the version the check gave it."""

    folder: str
    version: str
    path: str


def load(support_dir: str) -> Tuple[Dict[str, RecipeRecord], str]:
    """(recipe identifier -> record, why it did not read); absent is empty and no error."""
    path = os.path.join(support_dir, FILENAME)
    document, error = artifacts.load(path, SCHEMA)
    if error.startswith("no artifact"):
        return {}, ""
    if error:
        return {}, error
    found = document.get("recipes")
    if not isinstance(found, dict):
        return {}, "{} has no recipes object".format(path)
    recipes: Dict[str, RecipeRecord] = {}
    for folder, record in found.items():
        if isinstance(record, dict) and isinstance(record.get("releases"), list):
            recipes[str(folder)] = {
                # A list comprehension: the releases that are objects, as written.
                "releases": [
                    cast(Release, entry) for entry in record["releases"] if isinstance(entry, dict)
                ],
                "block_started_utc": str(record.get("block_started_utc") or ""),
                "blocking": bool(record.get("blocking")),
            }
    return recipes, ""


def save(support_dir: str, recipes: Dict[str, RecipeRecord]) -> str:
    """Write the record through `artifacts.publish`; the error, "" when it was written."""
    return artifacts.publish(os.path.join(support_dir, FILENAME), SCHEMA, {"recipes": recipes})


def file_identity(status: os.stat_result) -> str:
    return "{}:{}:{}:{}".format(status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns)


def sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def observe(
    recipes: Dict[str, RecipeRecord], observations: List[Observation], now: float
) -> List[str]:
    """Record each observation's release; the notes a light's details carry (restarts, unread)."""
    notes: List[str] = []
    stamp = epoch_stamp(now)
    for seen in observations:
        folder, version, path = seen["folder"], seen["version"], seen["path"]
        if not folder or not version or not path:
            continue
        record = recipes.setdefault(
            folder, {"releases": [], "block_started_utc": "", "blocking": False}
        )
        # A generator for the release already recorded under this version, None when there is none.
        existing = next(
            (entry for entry in record["releases"] if entry["version"] == version), None
        )
        try:
            status = os.stat(path)
        except OSError as stat_error:
            if existing is None:
                notes.append("{} {}: not recorded ({})".format(folder, version, stat_error))
            continue
        identity = file_identity(status)
        if existing is not None and existing.get("identity") == identity:
            continue
        if is_stand_in(path):
            if existing is None:
                notes.append(
                    "{} {}: not recorded, its download is a stand-in".format(folder, version)
                )
            continue
        try:
            digest = sha256_of(path)
        except OSError as read_error:
            notes.append("{} {}: not hashed ({})".format(folder, version, read_error))
            continue
        if existing is not None and existing["sha256"] == digest:
            existing["identity"] = identity
            continue
        if existing is not None:
            notes.append(
                "{} {}: new bytes under a version already recorded (sha256 {} replaced {}); its "
                "cooldown starts again".format(
                    folder, version, digest[:12], existing["sha256"][:12]
                )
            )
            existing["restarted_from_sha256"] = existing["sha256"]
            existing["restarted_utc"] = stamp
            existing["sha256"] = digest
            existing["first_seen_utc"] = stamp
            existing["identity"] = identity
            existing["file"] = os.path.basename(path)
            existing["kept"] = ""
            existing["seeded"] = False
            continue
        seeded = not record["releases"]
        first = epoch_stamp(min(now, status.st_mtime)) if seeded else stamp
        record["releases"].append(
            {
                "version": version,
                "sha256": digest,
                "first_seen_utc": first,
                "version_first_seen_utc": first,
                "file": os.path.basename(path),
                "identity": identity,
                "seeded": seeded,
                "restarted_from_sha256": "",
                "restarted_utc": "",
                "kept": "",
            }
        )
        record["releases"].sort(key=lambda entry: entry["version_first_seen_utc"])
        del record["releases"][:-HISTORY_KEPT]
    return notes


def service_key(bundle_id: str) -> str:
    return SERVICE_KEY_PREFIX + bundle_id


def observe_version(
    recipes: Dict[str, RecipeRecord], key: str, version: str, now: float, earlier: str = ""
) -> None:
    """Record an update service's release by its version; a version recorded once keeps its clock.

    `earlier` is a sighting of the same version already recorded elsewhere (the app's recipe
    record), taken when it comes first, so the same release is never given a later clock here.
    """
    if not key or not version:
        return
    record = recipes.setdefault(key, {"releases": [], "block_started_utc": "", "blocking": False})
    if any(entry["version"] == version for entry in record["releases"]):
        return
    moment = now
    before = epoch_of(earlier) if earlier else None
    if before is not None and before < now:
        moment = before
    stamp = epoch_stamp(moment)
    record["releases"].append(
        {
            "version": version,
            "sha256": "",
            "first_seen_utc": stamp,
            "version_first_seen_utc": stamp,
            "file": "",
            "identity": "",
            "seeded": False,
            "restarted_from_sha256": "",
            "restarted_utc": "",
            "kept": "",
        }
    )
    record["releases"].sort(key=lambda entry: entry["version_first_seen_utc"])
    del record["releases"][:-HISTORY_KEPT]


def is_stand_in(path: str) -> bool:
    return download_versions.is_stand_in(path)


def epoch_stamp(epoch: float) -> str:
    """An epoch in the `utc_stamp` format every artifact dates itself with."""
    moment = datetime.datetime.fromtimestamp(int(epoch), datetime.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_of(stamp: str) -> Optional[float]:
    moment = dtcommon.parse_utc_stamp(stamp)
    return None if moment is None else moment.timestamp()


def kept_root(support_dir: str) -> str:
    return os.path.join(support_dir, KEPT_DIRNAME)


def keep_copies(
    recipes: Dict[str, RecipeRecord], observations: List[Observation], support_dir: str
) -> List[str]:
    """Clone each observed download whose release has no kept copy yet; why any was not kept."""
    notes: List[str] = []
    for seen in observations:
        record = recipes.get(seen["folder"])
        if record is None:
            continue
        # A generator for this observation's release, kept only while the file is the one hashed.
        release = next(
            (entry for entry in record["releases"] if entry["version"] == seen["version"]), None
        )
        if release is None or (release["kept"] and os.path.isfile(release["kept"])):
            continue
        try:
            status = os.stat(seen["path"])
        except OSError:
            continue
        if file_identity(status) != release["identity"]:
            continue
        directory = os.path.join(kept_root(support_dir), seen["folder"], release["sha256"])
        target = os.path.join(directory, release["file"])
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as directory_error:
            notes.append("{}: no kept copy ({})".format(release["file"], directory_error))
            continue
        why = "" if os.path.isfile(target) else clones.clone_new(seen["path"], status, target)
        if why:
            notes.append("{} {}: no kept copy ({})".format(seen["folder"], release["version"], why))
            continue
        release["kept"] = target
    return notes


def prune_kept(recipes: Dict[str, RecipeRecord], support_dir: str, needed: Set[str]) -> List[str]:
    """Remove every kept copy not in `needed`, and any folder under the root no release names."""
    notes: List[str] = []
    root = kept_root(support_dir)
    named: Set[str] = set()
    for record in recipes.values():
        for release in record["releases"]:
            kept = release.get("kept") or ""
            if not kept:
                continue
            if kept in needed and os.path.isfile(kept):
                named.add(os.path.dirname(kept))
                continue
            release["kept"] = ""
    if not os.path.isdir(root) or os.path.islink(root):
        return notes
    removed = 0
    for folder in sorted(os.listdir(root)):
        folder_path = os.path.join(root, folder)
        if os.path.islink(folder_path) or not os.path.isdir(folder_path):
            continue
        for release_dir in sorted(os.listdir(folder_path)):
            release_path = os.path.join(folder_path, release_dir)
            if release_path in named or os.path.islink(release_path):
                continue
            try:
                shutil.rmtree(release_path)
                removed += 1
            except OSError as remove_error:
                notes.append("kept copy {} not removed ({})".format(release_path, remove_error))
        try:
            if not os.listdir(folder_path):
                os.rmdir(folder_path)
        except OSError:
            pass
    if removed:
        notes.append(
            "{} superseded, installed or unused".format(
                dtcommon.counted(removed, "kept copy", "kept copies")
            )
        )
    return notes


def describe_record(recipes: Dict[str, Any]) -> str:
    """One details line: how many recipes, update services and releases the record has."""
    releases = sum(len(record["releases"]) for record in recipes.values())
    services = sum(1 for key in recipes if key.startswith(SERVICE_KEY_PREFIX))
    return "  first seen: {} across {}{}".format(
        dtcommon.counted(releases, "release"),
        dtcommon.counted(len(recipes) - services, "recipe"),
        " and {}".format(dtcommon.counted(services, "update service")) if services else "",
    )
