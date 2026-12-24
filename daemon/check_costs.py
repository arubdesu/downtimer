"""What one light-3 recipe check cost besides its seconds: its download, and the mount lock.

T25 decides how many recipe checks run at once, and the seconds T26 logs per recipe cannot say
why a check was slow. Two figures can: whether the check downloaded a new file and how many
bytes, since a shared connection is the likely cost when one check pulls a whole installer, and
how long it waited for the run's one disk-image mount lock (`mounted_dmg.new_gate`) apart from
the time it spent mounting, since that lock serializes every check that mounts.

`run_checks` hands each check a `new_cost()`, the check fills it in (`note_report` once autopkg's
report is read, `note_mount` from `mounted_dmg` each time it asks the lock), and the run logs
`describe` on the per-recipe line and `summarize` on the `autopkg: recipe checks` line.

Unknown is not zero (rule 2). A check whose report was never read, because autopkg failed, was
refused or the check raised, has `downloaded` None and `download_bytes` None, and says so; a
report naming a file that is no longer there to size has `downloaded` True and `download_bytes`
None. Only a report with no download summary is "nothing downloaded", 0 bytes: autopkg writes
URLDownloader's summary for a new file only, so a 304 or a matching size and ETag leaves none.
"""

from typing import Any, Dict, List, Optional, Tuple, TypedDict

import transfer_bytes

# The summary keys autopkg writes when a downloader fetched a new file. Only the first carries
# rows with `download_path`; a report with the second alone downloaded something of unknown size.
DOWNLOAD_SUMMARY_KEYS = (transfer_bytes.DOWNLOAD_SUMMARY, "URLDownloader")


class CheckCost(TypedDict):
    """One recipe check's download and mount-lock figures.

    `downloaded` is True for a new file, False for none, None when not known. `download_bytes` is
    None when not known. `lock_asks` counts the times the check asked the mount lock, including an
    ask answered "not mounted, because mounting stopped earlier this run"; `mounts` counts the
    attaches it made while holding it.
    """

    downloaded: Optional[bool]
    download_bytes: Optional[int]
    lock_asks: int
    lock_wait_seconds: float
    mounts: int
    mount_seconds: float


def new_cost() -> CheckCost:
    """A check's figures before anything is known: no report read, the lock never asked."""
    return {
        "downloaded": None,
        "download_bytes": None,
        "lock_asks": 0,
        "lock_wait_seconds": 0.0,
        "mounts": 0,
        "mount_seconds": 0.0,
    }


def not_run() -> CheckCost:
    """A check held back before autopkg started: it transferred nothing, which is measured."""
    cost = new_cost()
    cost["downloaded"], cost["download_bytes"] = False, 0
    return cost


def download_of(report: Any) -> Tuple[Optional[bool], Optional[int]]:
    """(whether the `--check` downloaded a new file, its bytes) from autopkg's report plist.

    (None, None) for no report. (False, 0) for a report with no download summary. (True, bytes)
    from the sizes of the files `url_downloader_summary_result` names, and (True, None) when a
    named file is gone, a row names none, or the only summary is the older `URLDownloader` key.
    """
    if not isinstance(report, dict):
        return None, None
    summary = report.get("summary_results")
    summary = summary if isinstance(summary, dict) else {}
    # A generator: whether any downloader summary is present.
    if not any(key in summary for key in DOWNLOAD_SUMMARY_KEYS):
        return False, 0
    block = summary.get(transfer_bytes.DOWNLOAD_SUMMARY)
    rows = block.get("data_rows") if isinstance(block, dict) else None
    if not isinstance(rows, list) or not rows:
        return True, None
    total = 0
    for row in rows:
        path = str(row.get("download_path", "")) if isinstance(row, dict) else ""
        size = transfer_bytes.file_size(path) if path else None
        if size is None:
            return True, None
        total += size
    return True, total


def note_report(cost: Optional[CheckCost], report: Any) -> None:
    """Record what `report` says the check downloaded; None records nothing."""
    if cost is not None:
        cost["downloaded"], cost["download_bytes"] = download_of(report)


def note_mount(cost: Optional[CheckCost], waited: float, mounted: Optional[float]) -> None:
    """Add one ask of the mount lock: `waited` before it was held, `mounted` seconds attaching,
    reading and detaching while held, or None when the gate had stopped and nothing was mounted."""
    if cost is None:
        return
    cost["lock_asks"] += 1
    cost["lock_wait_seconds"] += waited
    if mounted is not None:
        cost["mounts"] += 1
        cost["mount_seconds"] += mounted


def describe_download(cost: CheckCost) -> str:
    """`downloaded 4096 bytes`, `downloaded, bytes unknown`, `nothing downloaded` or
    `download unknown`."""
    if cost["downloaded"] is None:
        return "download unknown"
    if not cost["downloaded"]:
        return "nothing downloaded"
    if cost["download_bytes"] is None:
        return "downloaded, bytes unknown"
    return "downloaded {} bytes".format(cost["download_bytes"])


def describe(cost: CheckCost) -> str:
    """The per-recipe line's figures: the download, then the mount lock when the check asked it."""
    described = describe_download(cost)
    if cost["lock_asks"]:
        described += ", mount lock waited {:.1f}s, mounting {:.1f}s".format(
            cost["lock_wait_seconds"], cost["mount_seconds"]
        )
    return described


def summarize(costs: Dict[str, CheckCost]) -> str:
    """The stage line's figures over every check run: downloads, bytes, and the mount lock.

    `1 of 6 downloaded, 583012345 bytes; mount lock waited 0.4s over 2 asks, mounting 1.3s`. A
    check whose download is unknown is counted as unknown, and the bytes are then "at least" the
    known sum, or "bytes unknown" when nothing known was downloaded: never a total that reads as
    complete. "" when no check ran.
    """
    if not costs:
        return ""
    values: List[CheckCost] = list(costs.values())
    # Comprehensions and generator sums: the checks that downloaded, then counts and totals.
    downloaded = [cost for cost in values if cost["downloaded"]]
    unknown = sum(1 for cost in values if cost["downloaded"] is None)
    known_bytes = sum(cost["download_bytes"] or 0 for cost in downloaded)
    unsized = sum(1 for cost in downloaded if cost["download_bytes"] is None)
    parts = ["{} of {} downloaded".format(len(downloaded), len(values))]
    if unknown:
        parts.append("{} unknown".format(unknown))
    if not unknown and not unsized:
        parts.append("{} bytes".format(known_bytes))
    elif known_bytes:
        parts.append("at least {} bytes".format(known_bytes))
    else:
        parts.append("bytes unknown")
    asks = sum(cost["lock_asks"] for cost in values)
    if not asks:
        return ", ".join(parts) + "; mount lock not asked"
    return ", ".join(parts) + "; mount lock waited {:.1f}s over {} {}, mounting {:.1f}s".format(
        sum(cost["lock_wait_seconds"] for cost in values),
        asks,
        "ask" if asks == 1 else "asks",
        sum(cost["mount_seconds"] for cost in values),
    )
