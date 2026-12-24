#!/usr/bin/env managed_python3
"""What a download said its version was, remembered by the identity the server gave the file.

Light 3 reads an offered version out of the file a `--check` left in the private cache on every
run: a zip's bundle, a flat package's Distribution or PackageInfo (`download_versions`), or the
bundle in a mounted disk image (`mounted_dmg`). The memo keeps each answer under the key that
says the file is the same one: the recipe identifier (the cache folder the receipt is in), which
copy it was matched to (`bundle:<id>` or `package:<id>`, because one download answers different
versions for different packages), the URL the URLDownloader step was given (its `Input`, not a
redirect it followed), the server's ETag and the exact length. A later check whose receipt shows
the same five answers from the memo and opens nothing; any part changing reads the file again
and replaces the entry (decision *A download's version is remembered by the identity the server
gave it*).

Only a strong ETag and an exact length make a key. A weak ETag (`W/`) says the content is
equivalent, not identical, and a length alone is not an identity, so either missing means no
memo and the file is read as before. A memo that is absent, unreadable or of another schema is
not used: the run reads every file and writes what it read in its place.

A reader that asked about a download and established nothing is kept too, under `unanswered`
with the same five parts, until a read of the same recipe and copy answers. The cache prune reads
both: a download the memo answers for every copy anyone asked about may become a stand-in, and
one a reader asked about without an answer is opened by that reader, so it stays real (`covers`).

`AutopkgVersionMemo` decides how it is used: `live` (the default) answers from it, `shadow` reads
every file anyway and logs whether the memo agreed, for when a vendor's or app's update hosting is
flaky and the operator wants evidence before trusting it, and `off` neither reads nor writes it.
"""

import os
import plistlib
import threading
from typing import Any, Dict, Optional, Tuple

import artifacts
import download_versions
import dtcommon
import dtconfig

FILENAME = "version-memo.json"
SCHEMA = 1
MODE_LIVE = "live"
MODE_SHADOW = "shadow"
MODE_OFF = "off"
MODES = (MODE_LIVE, MODE_SHADOW, MODE_OFF)
# RFC 9110's marker for a weak validator: the server promises equivalence, not the same bytes.
WEAK_ETAG_PREFIX = "W/"
# Which reader produced an entry: the two read different things from the same file.
READER_DOWNLOAD = "download"
READER_MOUNT = "mount"
# What a shadow-mode log line starts with when the memo and the file disagree, to grep for.
DISAGREEMENT = "version memo disagreement"
ENTRY_FIELDS = ("recipe", "match", "url", "etag", "size", "version", "build", "source", "reader")
UNANSWERED_FIELDS = ("recipe", "match", "url", "etag", "size", "reason", "read_utc")
# (recipe, match, url, etag, size)
Key = Tuple[str, str, str, str, str]
Memo = Dict[str, Any]
# Held across a save's read, merge and replace, so two stages of one process cannot each write
# their own copy over the other's. Between processes a lost entry costs one more read of a file.
SAVE_LOCK = threading.Lock()


def mode_of(config: Dict[str, Any]) -> str:
    """The configured mode; a value this does not know is `off`, logged, and never guessed at."""
    configured = str(dtconfig.setting(config, "autopkg", "version_memo")).strip().lower()
    if configured in MODES:
        return configured
    dtcommon.log(
        "version memo: AutopkgVersionMemo={!r} is not one of {}; off".format(
            configured, ", ".join(MODES)
        )
    )
    return MODE_OFF


def open_memo(support_dir: str, mode: str) -> Optional[Memo]:
    """The memo for one stage, or None for `off` or no support directory, which reads as today."""
    if mode not in (MODE_LIVE, MODE_SHADOW) or not support_dir:
        return None
    path = os.path.join(support_dir, FILENAME)
    document, error = artifacts.load(path, SCHEMA)
    if error and not error.startswith("no artifact"):
        dtcommon.log("version memo: not used this run, every file is read: " + error)
    return {
        "mode": mode,
        "path": path,
        "lock": threading.Lock(),
        "entries": entries_in(document),
        "written": {},
        "unanswered": unanswered_in(document),
        "unanswered_written": {},
        "answered": set(),
    }


def entries_in(document: Dict[str, Any]) -> Dict[Tuple[str, str], Dict[str, str]]:
    """The well-formed entries by (recipe, match); a malformed one is dropped, never repaired."""
    found: Dict[Tuple[str, str], Dict[str, str]] = {}
    listed = document.get("entries")
    for entry in listed if isinstance(listed, list) else []:
        if not isinstance(entry, dict):
            continue
        if not all(isinstance(entry.get(field), str) for field in ENTRY_FIELDS + ("read_utc",)):
            continue
        if not (entry["version"] or entry["build"]) or not strong(entry["etag"], entry["size"]):
            continue
        # A dict comprehension: the entry's own string fields, nothing a later schema added.
        found[(entry["recipe"], entry["match"])] = {
            field: str(entry[field]) for field in ENTRY_FIELDS + ("read_utc",)
        }
    return found


def unanswered_in(document: Dict[str, Any]) -> Dict[Tuple[str, str], Dict[str, str]]:
    """The well-formed `unanswered` records by (recipe, match); a malformed one is dropped."""
    found: Dict[Tuple[str, str], Dict[str, str]] = {}
    listed = document.get("unanswered")
    for record in listed if isinstance(listed, list) else []:
        if isinstance(record, dict) and all(
            isinstance(record.get(field), str) for field in UNANSWERED_FIELDS
        ):
            # A dict comprehension: the record's own string fields.
            found[(record["recipe"], record["match"])] = {
                field: str(record[field]) for field in UNANSWERED_FIELDS
            }
    return found


def strong(etag: str, size: str) -> bool:
    return bool(etag) and not etag.startswith(WEAK_ETAG_PREFIX) and size.isdigit()


def download_key(receipt_path: str, match: str) -> Tuple[Optional[Key], str]:
    """(the memo key of the download this receipt names, why there is none).

    The recipe is the cache folder the receipt sits in, `<cache>/<identifier>/receipts/<file>`,
    which autopkg names for the recipe's identifier whatever the command line called it.
    """
    if not receipt_path:
        return None, "no receipt"
    recipe = os.path.basename(os.path.dirname(os.path.dirname(receipt_path)))
    etag, size = download_versions.download_identity(receipt_path)
    if not strong(etag, size):
        return None, "the server named no strong ETag and exact length ({!r}, {!r})".format(
            etag, size
        )
    url = url_in_receipt(receipt_path)
    if not url:
        return None, "the download step names no url"
    return (recipe, match, url, etag, size), ""


def url_in_receipt(receipt_path: str) -> str:
    """The `url` input of the step whose download `download_identity` reads, the last one."""
    try:
        with open(receipt_path, "rb") as handle:
            steps = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    url = ""
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or "Processor" not in step:
            continue
        if str(step.get("Processor", "")).endswith(download_versions.END_OF_CHECK_PHASE):
            break
        output, given = step.get("Output"), step.get("Input")
        if isinstance(output, dict) and output.get("pathname"):
            url = str(given.get("url", "") or "") if isinstance(given, dict) else ""
    return url


def consult(
    memo: Optional[Memo], receipt_path: str, match: str
) -> Tuple[Optional[Key], Dict[str, str]]:
    """(this download's key, the entry to answer from); the entry is empty unless the mode is
    `live` and every part of the key matches. The caller calls `used` when it answers from it."""
    if memo is None:
        return None, {}
    key, _ = download_key(receipt_path, match)
    if key is None:
        return None, {}
    entry = recall(memo, key)
    return key, entry if memo["mode"] == MODE_LIVE else {}


def recall(memo: Memo, key: Key) -> Dict[str, str]:
    """The entry for `key` when its URL, ETag and length are all the same, else empty."""
    recipe, match, url, etag, size = key
    with memo["lock"]:
        entry = memo["entries"].get((recipe, match), {})
    if (entry.get("url"), entry.get("etag"), entry.get("size")) != (url, etag, size):
        return {}
    return dict(entry)


def used(key: Key, entry: Dict[str, str]) -> None:
    """Log a live answer from the memo, one line per hit."""
    dtcommon.log(
        "version memo: hit {} {} -> {} ({}), read {} from {} (ETag {}, {} bytes)".format(
            key[0],
            key[1],
            entry["version"] or entry["build"],
            entry["source"],
            entry["read_utc"],
            key[2],
            key[3],
            key[4],
        )
    )


def settle(
    memo: Optional[Memo],
    key: Optional[Key],
    reader: str,
    figures: Tuple[str, str, str],
    unread: str = "",
) -> None:
    """Record what `reader` read from the file this run, and in shadow mode compare it.

    `figures` is (version, build, source). A read that established nothing is never recorded as
    an entry, because unknown is not zero; it is recorded as `unanswered`, which keeps the file
    real for the cache prune, and in shadow mode logged against the memo's answer. A read that
    answers clears its copy's `unanswered`. An entry that agrees is kept as it is, so
    `read_utc` stays the date the file was first read.
    """
    if memo is None or key is None:
        return
    version, build, source = figures
    previous = recall(memo, key)
    if previous.get("reader") != reader:
        previous = {}
    if memo["mode"] == MODE_SHADOW and previous:
        described = "{} {} url={} etag={} size={}: memo {} ({}), read {}".format(
            key[0],
            key[1],
            key[2],
            key[3],
            key[4],
            figure_text(previous["version"], previous["build"]),
            previous["read_utc"],
            figure_text(version, build) if version or build else "nothing",
        )
        if not (version or build):
            dtcommon.log("version memo unread: {} ({})".format(described, unread))
        elif (previous["version"], previous["build"]) == (version, build):
            dtcommon.log("version memo agreement: " + described)
        else:
            dtcommon.log("{}: {}".format(DISAGREEMENT, described))
    recipe, match, url, etag, size = key
    with memo["lock"]:
        asked = memo["unanswered"].get((recipe, match), {})
        if version or build:
            if asked:
                del memo["unanswered"][(recipe, match)]
                memo["unanswered_written"].pop((recipe, match), None)
                memo["answered"].add((recipe, match))
        elif [asked.get(part) for part in ("url", "etag", "size", "reason")] != [
            url,
            etag,
            size,
            unread,
        ]:
            # A changed record only: an unchanged one keeps its date and costs no write.
            record = {"recipe": recipe, "match": match, "url": url, "etag": etag, "size": size}
            record.update(reason=unread, read_utc=dtcommon.utc_stamp())
            memo["unanswered"][(recipe, match)] = record
            memo["unanswered_written"][(recipe, match)] = record
            memo["answered"].discard((recipe, match))
    if not (version or build):
        return
    if previous and (previous["version"], previous["build"]) == (version, build):
        return
    entry = {
        "recipe": recipe,
        "match": match,
        "url": url,
        "etag": etag,
        "size": size,
        "version": version,
        "build": build,
        "source": source,
        "reader": reader,
        "read_utc": dtcommon.utc_stamp(),
    }
    with memo["lock"]:
        memo["entries"][(recipe, match)] = entry
        memo["written"][(recipe, match)] = entry


def figure_text(version: str, build: str) -> str:
    """`1.2 (345)`, or whichever half there is."""
    if version and build and build != version:
        return "{} ({})".format(version, build)
    return version or build


def save(memo: Optional[Memo]) -> None:
    """Write this stage's new entries over whatever the file has now, atomically.

    Merged with a fresh read rather than written from the copy opened at the start, because the
    stages of one light each open their own and the last to save would otherwise drop the rest.
    A file that does not read is replaced: nothing in it was being used.
    """
    if memo is None or not (memo["written"] or memo["unanswered_written"] or memo["answered"]):
        return
    with SAVE_LOCK:
        document, _ = artifacts.load(memo["path"], SCHEMA)
        merged = entries_in(document)
        unanswered = unanswered_in(document)
        with memo["lock"]:
            merged.update(memo["written"])
            for answered in memo["answered"]:
                unanswered.pop(answered, None)
            unanswered.update(memo["unanswered_written"])
        # Comprehensions in key order, so the file diffs cleanly between runs.
        payload = {
            "entries": [merged[key] for key in sorted(merged)],
            "unanswered": [unanswered[key] for key in sorted(unanswered)],
        }
        artifacts.publish_or_log(memo["path"], SCHEMA, payload, "version memo")


def covers(memo: Optional[Memo], receipt_path: str) -> bool:
    """Whether the next check of the download this receipt names answers from the memo alone.

    For the cache prune: a download the next check will not open may be stood in for. Live mode
    only, at least one entry for exactly this download, no entry for the same recipe naming a
    different one, and no `package:` entry without a version, since `upstream_from_download`
    answers only from a version and either reader would open the file. And no reader asked
    about this download without an answer: that reader opens it again. A copy nobody has asked
    about yet is not known here; when one is, it reads the stand-in as unknown and is recorded
    as `unanswered`, so the next prune withdraws the stand-in and the check after downloads it.
    """
    if memo is None or memo["mode"] != MODE_LIVE:
        return False
    key, _ = download_key(receipt_path, "")
    if key is None:
        return False
    recipe, _, url, etag, size = key
    with memo["lock"]:
        # A comprehension: this recipe's entries, whatever copy each was matched to.
        same_recipe = [entry for (name, _), entry in memo["entries"].items() if name == recipe]
        # A comprehension: what readers of this recipe asked about this same file and did not get.
        asked = [
            record
            for (name, _), record in memo["unanswered"].items()
            if name == recipe
            and (record["url"], record["etag"], record["size"]) == (url, etag, size)
        ]
    if not same_recipe or asked:
        return False
    return all(
        (entry["url"], entry["etag"], entry["size"]) == (url, etag, size)
        and (entry["version"] or not entry["match"].startswith("package:"))
        for entry in same_recipe
    )
