"""autopkg's own cache over a size threshold, and autopkg's commands that clear it per recipe.

Nothing in autopkg prunes its cache. Every run of a recipe whose package or download is named for
its version leaves another beside the last, and a recipe that unpacks a payload leaves its work
directories behind, so the cache only grows: 23.2 GB on the development Mac on 2026-12-12.

So, when the cache's total passes `AutopkgOperatorCacheThresholdGB` (2 GB unless set, 0 off), one
optional row hands over `autopkg clear-cache <identifier>` per recipe folder, the largest first
(decision *autopkg's own cache is cleared per recipe by autopkg, not trimmed by hand*). It is
autopkg's own command because autopkg owns the layout: a planner here that kept the newest file
of each kind had to know every processor's naming, and still left 4 GB here, over the default.
`autopkg clear-cache --dry-run all` and `autopkg clear-cache all` close the list, offered only
while nothing in the cache is held. A folder that frees less than 100 MB gets no line of its own
(`LISTED_FLOOR_BYTES`), and the finding states the threshold that would hold every recipe's
current and one previous version (`suggested_cap_sentence`), so the person can raise the cap to
what is legitimately kept (decision *AutoPkg's cache finding states the threshold that would hold
every recipe's current and one previous version*).

Clearing a folder costs its recipe one thing: the next run downloads again, because URLDownloader
sends its conditional headers only when the file is on disk. A folder holding a path another row
or light reads (the package an *Updates ready* row hands over, a pin report light 2 reads) is not
offered until that path is used: clearing ChatGPT's folder while its built update waits would
throw away the package the operator is about to install.

The total is walked on every report build rather than cached between runs: `du -sk` over 23.2 GB
took 0.19s warm. An entry that does not read is not measured, and the total is then a floor: a
floor over the threshold still reports, and one under it says nothing was measured rather than
that the cache is small. Nothing here removes anything.

Every size here is what deleting would free (`clones.freed_bytes`), not a file's length: a
download downtimer's private cache holds as a clone of this one shares its bytes, and counting
them here would offer a clear that frees nothing. A file whose private size does not read is
counted at its length, and the row says the total may count shared bytes.

A product cached more than once inside this cache, Go under `com.github.grahamgilbert.install.go`
and `local.install.Go`, gets a line of its own for each folder no override names, with the
command for that folder (decision *A product is cached once*, its paragraph *A product cached
twice in AutoPkg's cache is named, with the copy no override uses*). Folders are one product
when they share a product name or one sits in an override's parent chain. Where no override,
or more than one, names a folder of the product, which copy the operator's runs use is not
known, and the detail names the folders with no command.
"""

import os
import stat
from typing import Any, Dict, List, Optional, Set, Tuple, TypedDict

import cache_prune
import clones
import dtcommon
import dtconfig
import override_download
from resolution_model import (
    TIER_PER_ITEM,
    Resolution,
    ResolutionItem,
    item,
    make_resolution,
    shell_argument,
    shell_command,
)

CATEGORY = "autopkg-cache"
# Decimal, as Finder and `cache_prune.size_text` count.
BYTES_PER_GB = 10**9
DRY_RUN_COMMAND = "autopkg clear-cache --dry-run all"
CLEAR_COMMAND = "autopkg clear-cache all"
# A line that frees less is not listed (operator, review 06): one version under 100 MB is not
# worth knowing about, even counting what an APFS clone shares. The closing clear-all still takes
# it. build_caches reads this too, so every cache line has the one floor. A constant, not a key.
LISTED_FLOOR_BYTES = 100 * 10**6
# What the suggested cap keeps per recipe folder: its current file and one previous version, the
# most a rollback needs (operator, review 06), at the folder's top, where built packages land, and
# in its `downloads/`. A download's `.info.json` sidecar is not a version.
ROLLBACK_VERSIONS = 2
DOWNLOADS = "downloads"
# The suggested cap is rounded up to this, so the figure is a value `defaults write` takes as is.
SUGGESTED_STEP_BYTES = 10**8
# The type segment of a recipe identifier, dropped to name the product: `local.install.ChatGPT`
# is ChatGPT's cache, so nobody reads the line as removing the app.
RECIPE_TYPES = ("install", "download", "pkg", "munki", "audit", "jss", "jamf", "intune")


class Folder(TypedDict):
    """One recipe folder at the cache's top, measured."""

    identifier: str
    path: str
    bytes: int
    # Protected paths inside it; a folder holding any is not offered.
    held: List[str]


class Survey(TypedDict):
    root: str
    threshold_bytes: int
    total_bytes: int
    # "<name> (<error>)" for each top-level entry that did not read; its size is unknown, not 0.
    unread: List[str]
    # The cache was not read at all, so no total exists: not small, unknown.
    not_looked: str
    # Paths under the root that another row or light reads, which clearing would remove.
    held: List[str]
    # Every top-level directory that read, in listing order.
    folders: List[Folder]
    # Files counted at their length because their private size did not read.
    size_unread: int
    # Each product with more than one folder, as `duplicates` groups them.
    duplicates: List["Duplicate"]
    # What every recipe's current and one previous version take (`rollback_bytes`), and the
    # folders where that did not read, which make it a floor.
    rollback_bytes: int
    rollback_unread: List[str]


class Duplicate(TypedDict):
    """One product cached under more than one recipe folder."""

    product: str
    # The folder an override names, which the operator's runs use; "" when that is not known.
    in_use: str
    # Why `in_use` is "", else "".
    unknown: str
    # Every folder of the product, largest first.
    folders: List[Folder]


def threshold_bytes(config: Dict[str, Any]) -> int:
    """The threshold in bytes; 0 when it is off. A value that is not a number is the default."""
    configured = dtconfig.setting(config, "autopkg", "operator_cache_threshold_gb")
    try:
        gigabytes = float(configured)
    except (TypeError, ValueError):
        dtcommon.log(
            "AutopkgOperatorCacheThresholdGB {!r} is not a number; using the default".format(
                configured
            )
        )
        gigabytes = float(dtconfig.FALLBACK_DEFAULTS["autopkg"]["operator_cache_threshold_gb"])
    return int(gigabytes * BYTES_PER_GB) if gigabytes > 0 else 0


def survey(
    root: str,
    threshold: int,
    protected: Set[str],
    download_pins: Optional[Dict[str, override_download.Pin]] = None,
) -> Survey:
    """The cache's total, which protected paths are inside it, and the products cached twice.

    `download_pins` is override_download.pins: which folders an override names, and its chain.
    """
    surveyed: Survey = {
        "root": root,
        "threshold_bytes": threshold,
        "total_bytes": 0,
        "unread": [],
        "not_looked": "",
        "held": [],
        "folders": [],
        "size_unread": 0,
        "duplicates": [],
        "rollback_bytes": 0,
        "rollback_unread": [],
    }
    if not root or not os.path.lexists(root):
        return surveyed
    try:
        names = sorted(os.listdir(root))
    except OSError as list_error:
        surveyed["not_looked"] = "{} did not list ({})".format(root, type(list_error).__name__)
        return surveyed
    root_real = os.path.realpath(root) + os.sep
    # A sorted list comprehension of each protected path that exists inside the cache, compared
    # by real location so a link or `..` in a receipt's path still matches.
    surveyed["held"] = sorted(
        path
        for path in protected
        if path and os.path.realpath(path).startswith(root_real) and os.path.lexists(path)
    )
    for name in names:
        path = os.path.join(root, name)
        try:
            size, size_unread = entry_bytes(path)
        except OSError as read_error:
            surveyed["unread"].append("{} ({})".format(name, type(read_error).__name__))
            continue
        surveyed["total_bytes"] += size
        surveyed["size_unread"] += size_unread
        if os.path.isdir(path) and not os.path.islink(path):
            folder_real = os.path.realpath(path) + os.sep
            # A list comprehension of the held paths inside this folder.
            held = [
                held_path
                for held_path in surveyed["held"]
                if os.path.realpath(held_path).startswith(folder_real)
            ]
            surveyed["folders"].append(
                {"identifier": name, "path": path, "bytes": size, "held": held}
            )
            try:
                surveyed["rollback_bytes"] += rollback_bytes(path)
            except OSError as rollback_error:
                surveyed["rollback_unread"].append(
                    "{} ({})".format(name, type(rollback_error).__name__)
                )
    surveyed["duplicates"] = duplicates(surveyed["folders"], download_pins or {})
    return surveyed


def duplicates(
    folders: List[Folder], download_pins: Dict[str, override_download.Pin]
) -> List[Duplicate]:
    """Each product with more than one folder, and the one folder an override names, if one."""
    # Dict comprehensions: each override's identifier to its Pin, and each identifier in an
    # override's chain to that override's product key.
    by_override = {pin["override_identifier"]: pin for pin in download_pins.values()}
    chain_owner = {
        member: product_key(pin["override_identifier"])
        for pin in download_pins.values()
        for member in pin["chain"]
        if pin["override_identifier"]
    }
    groups: Dict[str, List[Folder]] = {}
    for folder in folders:
        key = chain_owner.get(folder["identifier"]) or product_key(folder["identifier"])
        groups.setdefault(key, []).append(folder)
    found: List[Duplicate] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        members = sorted(members, key=lambda folder: (-folder["bytes"], folder["identifier"]))
        # A list comprehension of the folders an override names.
        named = [folder["identifier"] for folder in members if folder["identifier"] in by_override]
        unknown = ""
        if not named:
            unknown = "no override names any of them"
        elif len(named) > 1:
            unknown = "more than one override names them ({})".format(", ".join(named))
        found.append(
            {
                "product": product_name(named[0] if len(named) == 1 else members[0]["identifier"]),
                "in_use": named[0] if len(named) == 1 else "",
                "unknown": unknown,
                "folders": members,
            }
        )
    return sorted(found, key=lambda duplicate: duplicate["product"].lower())


def product_key(identifier: str) -> str:
    """The product an identifier's folder caches, collapsed so `go` and `Go` meet."""
    return "".join(
        character for character in product_name(identifier).lower() if character.isalnum()
    )


def product_name(identifier: str) -> str:
    """`local.install.ChatGPT` -> `ChatGPT`; the identifier itself when it has no type segment."""
    parts = identifier.split(".")
    for index, part in enumerate(parts[:-1]):
        if part.lower() in RECIPE_TYPES:
            return ".".join(parts[index + 1 :])
    return identifier


def rollback_bytes(folder: str) -> int:
    """What a recipe folder's current and one previous version free: the `ROLLBACK_VERSIONS`
    newest files by mtime at its top and in its `downloads/`, sidecars aside. Raises OSError on
    a listing or a file that does not read; a missing `downloads/` holds nothing."""
    kept = 0
    for directory in (folder, os.path.join(folder, DOWNLOADS)):
        if directory != folder and not os.path.isdir(directory):
            continue
        versions: List[Tuple[float, int]] = []
        with os.scandir(directory) as listing:
            for entry in listing:
                if entry.name.endswith(clones.INFO_SUFFIX) or not entry.is_file(
                    follow_symlinks=False
                ):
                    continue
                status = entry.stat(follow_symlinks=False)
                versions.append((status.st_mtime, clones.freed_bytes(entry.path, status)[0]))
        # Newest first: the current version, then the previous one.
        versions.sort(reverse=True)
        kept += sum(size for _, size in versions[:ROLLBACK_VERSIONS])
    return kept


def suggested_cap_sentence(found: Survey) -> str:
    """The threshold that would hold every recipe's current and one previous version, rounded up
    to a tenth of a GB, and how to set it; a floor where a folder did not read."""
    step = found["rollback_bytes"] + SUGGESTED_STEP_BYTES - 1
    gigabytes = (step // SUGGESTED_STEP_BYTES) * SUGGESTED_STEP_BYTES / BYTES_PER_GB
    unread = (
        " At least that: {} did not read ({}), so their versions are not counted.".format(
            dtcommon.counted(len(found["rollback_unread"]), "folder"),
            "; ".join(found["rollback_unread"]),
        )
        if found["rollback_unread"]
        else ""
    )
    return (
        " {:.1f} GB would hold every recipe's current and one previous download: the two newest "
        "files at each recipe folder's top, where built packages land, and the two newest in its "
        "downloads folder. To keep that much and list only what is beyond it: `defaults write "
        "com.github.arubdesu.downtimer AutopkgOperatorCacheThresholdGB -float {:.1f}`.{}".format(
            gigabytes, gigabytes, unread
        )
    )


def entry_bytes(path: str) -> Tuple[int, int]:
    """(what deleting `path` would free, files whose private size did not read), links not
    followed. Raises OSError on anything unread."""
    status = os.lstat(path)
    if not stat.S_ISDIR(status.st_mode):
        size, exact = clones.freed_bytes(path, status)
        return size, 0 if exact else 1
    errors: List[OSError] = []
    total = unread = 0
    for directory, _, names in os.walk(path, onerror=errors.append):
        for name in names:
            member = os.path.join(directory, name)
            size, exact = clones.freed_bytes(member, os.lstat(member))
            total += size
            unread += 0 if exact else 1
    if errors:
        raise errors[0]
    return total, unread


def measured(found: Survey) -> str:
    """Why the survey does not establish where the total stands, or "" when it does.

    Unread entries make the total a floor: over the threshold that is still a measurement, under
    it the cache may be anything.
    """
    if found["not_looked"]:
        return found["not_looked"]
    if found["unread"] and found["total_bytes"] < found["threshold_bytes"]:
        template = "{} did not read, and the {} that did is under the {} threshold: {}"
        return template.format(
            dtcommon.counted(len(found["unread"]), "entry", "entries"),
            cache_prune.size_text(found["total_bytes"]),
            cache_prune.size_text(found["threshold_bytes"]),
            "; ".join(found["unread"]),
        )
    return ""


def over_text(total: int, threshold: int) -> str:
    """How far `total` is past `threshold`, to two places in the threshold's own unit.

    The heading is a finding's identity with its digits masked, so the unit must not move with
    the amount: a cache going from 1.2 GB over to 900 MB over would rename the finding and drop
    its snooze. Pinning the unit to the threshold's keeps the masked heading the same.
    """
    unit = cache_prune.size_text(threshold).split()[-1]
    # Each unit's divisor, matching cache_prune.size_text's decimal units.
    scale = {"GB": 10**9, "MB": 10**6, "KB": 10**3}.get(unit, 1)
    return "{:.2f} {}".format((total - threshold) / scale, unit)


def standing_sentence(found: Survey) -> str:
    """Where the measured total stands against the threshold, for a re-check's outcome line.

    Only for a survey `measured` accepts: unread entries make an over-threshold total a floor,
    and the sentence says so rather than stating the floor as the size.
    """
    total, threshold = found["total_bytes"], found["threshold_bytes"]
    floor = "at least " if found["unread"] else ""
    unread = (
        ", with {} that did not read".format(
            dtcommon.counted(len(found["unread"]), "entry", "entries")
        )
        if found["unread"]
        else ""
    )
    shared = shared_note(found)
    if total < threshold:
        return "AutoPkg's cache is now {}, under its {} threshold{}.".format(
            cache_prune.size_text(total), cache_prune.size_text(threshold), shared
        )
    return "AutoPkg's cache is now {}{}, {} over its {} threshold{}{}.".format(
        floor,
        cache_prune.size_text(total),
        over_text(total, threshold),
        cache_prune.size_text(threshold),
        unread,
        shared,
    )


def shared_note(found: Survey) -> str:
    """The clause saying the total may count shared bytes, when any private size did not read."""
    return clones.caveat(found["size_unread"]).replace(";", ",", 1)


def duplicate_items(found: Survey) -> Tuple[List[ResolutionItem], Set[str], List[str]]:
    """(a line per folder of a product cached twice that no override names, those folders' paths,
    the sentences for products whose folder in use is not known)."""
    items: List[ResolutionItem] = []
    covered: Set[str] = set()
    unknown: List[str] = []
    for duplicate in found["duplicates"]:
        listed = ", ".join(
            "{} ({})".format(folder["identifier"], cache_prune.size_text(folder["bytes"]))
            for folder in duplicate["folders"]
        )
        if not duplicate["in_use"]:
            unknown.append(
                "{} is cached {} times: {}; {}, so which one your runs use is not known and no "
                "copy is offered as the spare.".format(
                    duplicate["product"], len(duplicate["folders"]), listed, duplicate["unknown"]
                )
            )
            continue
        for folder in duplicate["folders"]:
            if folder["identifier"] == duplicate["in_use"] or folder["held"]:
                continue
            covered.add(folder["path"])
            items.append(
                item(
                    "{} Cache, a second copy: {} ({}); your override uses {}".format(
                        duplicate["product"],
                        cache_prune.size_text(folder["bytes"]),
                        folder["identifier"],
                        duplicate["in_use"],
                    ),
                    folder["path"],
                    shell_command("autopkg clear-cache", shell_argument(folder["identifier"])),
                )
            )
    return items, covered, unknown


def resolve(found: Survey) -> List[Resolution]:
    """The row for a product cached more than once, whatever the cache's size, then the optional
    row for a cache over its threshold, or one saying the total is unknown."""
    spares, covered, unknown_copies = duplicate_items(found)
    return duplicates_resolution(spares, unknown_copies) + size_resolution(found, covered)


def duplicates_resolution(
    spares: List[ResolutionItem], unknown_copies: List[str]
) -> List[Resolution]:
    """A product's second copy in AutoPkg's cache, on its own row so the threshold never hides it:
    the operator wants one cache per product, at any size. Optional, like the size row."""
    if not spares and not unknown_copies:
        return []
    unknown_note = (" " + " ".join(unknown_copies)) if unknown_copies else ""
    if not spares:
        return [
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                actionable=False,
                key="autopkg-cache.duplicate-product",
                detail=(
                    "AutoPkg's cache holds more than one folder for the same product.{} Once one "
                    "override names the folder your runs use, the other gets a line here with "
                    "the command that clears it.".format(unknown_note)
                ),
                count=0,
                command="",
                command_note="Nothing to run. Re-check This walks the cache again.",
            )
        ]
    return [
        make_resolution(
            category=CATEGORY,
            tier=TIER_PER_ITEM,
            blocks_light=False,
            # The first `{}` is the counted noun, as on the size row.
            key="autopkg-cache.clear-duplicates",
            detail=(
                "Each line is a folder in AutoPkg's cache for a product another folder already "
                "holds, the one your override uses. Clearing it costs nothing on your runs, which "
                "never read it.{}".format(unknown_note)
            ),
            count=len(spares),
            command="",
            command_note=(
                "If `autopkg clear-cache` answers that no valid recipe was found, no recipe "
                "autopkg can reach uses that folder any more: move it to the Trash in Finder. "
                "Re-check This walks the cache again."
            ),
            items=spares,
        )
    ]


def size_resolution(found: Survey, covered: Set[str]) -> List[Resolution]:
    """The optional row for a cache over its threshold, or one saying the total is unknown.
    `covered` is the folders the duplicates row already offers, which are not listed twice."""
    if not found["threshold_bytes"]:
        return []
    why = measured(found)
    if why:
        return [
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                actionable=False,
                key="autopkg-cache.not-measured",
                detail=(
                    "Its total was not established: {}. Unknown is not small, so whether it is "
                    "over the threshold is not reported either way.".format(why)
                ),
                count=0,
                command="",
                command_note="Nothing to run. Re-check This walks the cache again.",
            )
        ]
    total, threshold = found["total_bytes"], found["threshold_bytes"]
    if total < threshold:
        return []
    unread_note = (
        " {} did not read, so the total is at least this: {}.".format(
            dtcommon.counted(len(found["unread"]), "entry", "entries"), "; ".join(found["unread"])
        )
        if found["unread"]
        else ""
    )
    # Largest first: a list comprehension of every folder worth a line, then the sort.
    listed = sorted(
        [folder for folder in found["folders"] if folder["bytes"] >= LISTED_FLOOR_BYTES],
        key=lambda folder: (-folder["bytes"], folder["identifier"]),
    )
    # A comprehension: the folders with no line of their own yet, which the spares do not name.
    offered = [folder for folder in listed if not folder["held"] and folder["path"] not in covered]
    withheld = [folder for folder in listed if folder["held"]]
    items: List[ResolutionItem] = [
        item(
            "{} Cache: {} ({})".format(
                product_name(folder["identifier"]),
                cache_prune.size_text(folder["bytes"]),
                folder["identifier"],
            ),
            folder["path"],
            shell_command("autopkg clear-cache", shell_argument(folder["identifier"])),
        )
        for folder in offered
    ]
    if not found["held"]:
        items.append(
            item("Everything: dry run of clearing the whole cache", found["root"], DRY_RUN_COMMAND)
        )
        items.append(
            item(
                "Everything: clear the whole cache, {}".format(cache_prune.size_text(total)),
                found["root"],
                CLEAR_COMMAND,
            )
        )
    withheld_note = (
        " Not offered while something still reads from it: {}. Install from its Updates ready "
        "row first, and its line appears on the next re-check.".format(
            "; ".join(
                "{} Cache ({}), holding {}".format(
                    product_name(folder["identifier"]),
                    cache_prune.size_text(folder["bytes"]),
                    ", ".join(folder["held"]),
                )
                for folder in withheld
            )
        )
        if withheld
        else ""
    )
    held_note = (
        " Clearing everything is not offered while the cache holds what another row or light "
        "reads: {}.".format(", ".join(found["held"]))
        if found["held"]
        else ""
    )
    detail = (
        "{} contains {}, {} over the {} threshold (AutopkgOperatorCacheThresholdGB).{} A large "
        "cache is not a fault, so nothing fails for it. Each line clears one recipe's cache, the "
        "largest first: its downloads, built packages, receipts and work folders, never the "
        "app. Clear what you like, press Re-check This, and stop when the row clears. The cost is "
        "one full download for that recipe on its next run, since there is then no local file to "
        "compare the server's ETag and Last-Modified with.{}{}{}{}".format(
            found["root"],
            cache_prune.size_text(total),
            over_text(total, threshold),
            cache_prune.size_text(threshold),
            suggested_cap_sentence(found),
            unread_note,
            withheld_note,
            held_note,
            " The total {}: {} whose private size did not read.".format(
                clones.SHARED_CAVEAT, dtcommon.counted(found["size_unread"], "file")
            )
            if found["size_unread"]
            else "",
        )
    )
    return [
        make_resolution(
            category=CATEGORY,
            tier=TIER_PER_ITEM,
            blocks_light=False,
            # The count leads and counts items, as every row's does, so one item reads "1 line".
            key="autopkg-cache.over-threshold",
            title_args={
                "over": over_text(total, threshold),
                "threshold": cache_prune.size_text(threshold),
            },
            detail=detail,
            count=len(items),
            command="",
            command_note=(
                "If `autopkg clear-cache` answers that no valid recipe was found, no recipe "
                "autopkg can reach uses that folder any more: move it to the Trash in Finder. "
                "Re-check This walks the cache again. To change when this appears: `defaults "
                "write com.github.arubdesu.downtimer AutopkgOperatorCacheThresholdGB -float "
                "<gigabytes>`, or 0 to turn it off."
            ),
            items=items,
        )
    ]
