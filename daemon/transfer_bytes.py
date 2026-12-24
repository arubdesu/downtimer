"""Network bytes counted where downtimer knows them, and the transfers it cannot count.

Stdlib only, so `dtcommon.run` can call it without an import cycle.

No public API reports another process's network bytes: `NetworkStatistics.framework`, which
`nettop` reads, is private, and neither is used. So bytes are counted at the source:

- **curl.** Every `/usr/bin/curl` the daemon runs goes through `dtcommon.run`, which appends a
  `--write-out` that switches to stderr (`%{stderr}`, curl 7.63 and later) and prints
  `size_download`, the body bytes curl received, on a marked line. `take_size` removes that line
  before any caller reads stderr, so error messages are unchanged. A curl that already has a
  `--write-out` (`nvm_mirror`'s status line) gets the marker appended to its own format, since
  curl keeps only the last `--write-out`. No process is added.
- **autopkg.** A light-3 `--check` writes a report plist: each `url_downloader_summary_result`
  row names a file URLDownloader downloaded, and the sum of their sizes is the run's bytes. No
  such row is a "not modified" answer, 0 bytes. A CLI `.download` ask writes no report, so its
  receipt is read instead, the one `upstream_from_download` reads for the same ask. autopkg
  writes a processor's output variable into the receipt only when its value is truthy
  (`if processor.env.get(key)` in autopkglib, 3.0.0 here), so an unchanged download's step has
  no `download_changed` at all: a downloader step (`URLDownloader`, `URLDownloaderPython`, or
  any step with a `pathname` beside `download_changed` or `url_downloader_summary_result`) with
  no summary is 0, and one with a summary, which autopkg writes for a new file and for a
  missing file fetched again, is the size of the file it names (its `file_size` output when the
  file is gone). The metadata requests inside a
  recipe (a GitHub API call, the 304 itself) are not counted, so autopkg's figure is installer
  bytes. A server that ignores the conditional request sends the whole body to a temporary
  file that URLDownloader discards when the headers match, and nothing records that; such a
  check also reads as 0.
- **Not measured**, recorded by name and never as 0 (rule 2): `git` (`ls-remote`, `fetch`),
  `softwareupdate` (softwareupdated's catalog traffic is its own), the macadmins extension's SOFA
  tables, and a curl that wrote no size because it was stopped.
"""

import os
import plistlib
from typing import Any, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

import binary_version

CURL = "/usr/bin/curl"
WRITE_OUT_FLAGS = ("-w", "--write-out")
SIZE_MARKER = "downtimer-size-download:"
SIZE_WRITE_OUT = "%{stderr}\n" + SIZE_MARKER + "%{size_download}\n"
SOFTWAREUPDATE = "softwareupdate"
GIT_NETWORK_COMMANDS = ("ls-remote", "fetch", "clone", "pull")
DOWNLOAD_SUMMARY = "url_downloader_summary_result"
SOURCE_STDIN_URL = "curl (URL on stdin)"


def instrument(argv: Sequence[str]) -> Tuple[List[str], bool]:
    """(argv with the size write-out, True) for a curl, or (argv unchanged, False)."""
    command = list(argv)
    if not command or command[0] != CURL:
        return command, False
    for index, argument in enumerate(command[:-1]):
        if argument in WRITE_OUT_FLAGS:
            command[index + 1] = command[index + 1] + SIZE_WRITE_OUT
            return command, True
    return command + ["--write-out", SIZE_WRITE_OUT], True


def take_size(stderr: str) -> Tuple[str, Optional[int]]:
    """(stderr without the marked line, the bytes it states or None when it states none)."""
    kept: List[str] = []
    size: Optional[int] = None
    for line in stderr.split("\n"):
        if line.startswith(SIZE_MARKER):
            figure = line[len(SIZE_MARKER) :].strip()
            size = int(figure) if figure.isdigit() else size
            continue
        kept.append(line)
    cleaned = "\n".join(kept)
    # The write-out starts with a newline of its own; drop it so an empty stderr stays empty.
    return (cleaned[:-1] if cleaned.endswith("\n") else cleaned), size


def curl_source(argv: Sequence[str]) -> str:
    """The host a curl asked, or a label when the URL went in on stdin (`-K -`)."""
    for argument in reversed(list(argv)):
        if argument.startswith(("http://", "https://")):
            return urlsplit(argument).hostname or argument
    return SOURCE_STDIN_URL


def unmeasured_source(argv: Sequence[str]) -> str:
    """The name of a network transfer this argv makes that nothing counts, or ""."""
    if not argv:
        return ""
    program = os.path.basename(argv[0])
    if program == SOFTWAREUPDATE:
        return SOFTWAREUPDATE
    if program == "git" and any(argument in GIT_NETWORK_COMMANDS for argument in argv[1:]):
        return "git"
    return ""


def file_size(path: str) -> Optional[int]:
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def report_download_bytes(report: Any) -> Optional[int]:
    """Bytes a `--check` downloaded, from its report plist; 0 for "not modified".

    None when a row names a file that is no longer there to size: unknown is not zero.
    """
    if not isinstance(report, dict):
        return None
    summary = report.get("summary_results")
    block = summary.get(DOWNLOAD_SUMMARY) if isinstance(summary, dict) else None
    if not isinstance(block, dict):
        return 0
    total = 0
    rows = block.get("data_rows")
    for row in rows if isinstance(rows, list) else []:
        path = str(row.get("download_path", "")) if isinstance(row, dict) else ""
        size = file_size(path) if path else None
        if size is None:
            return None
        total += size
    return total


DOWNLOADER_PROCESSORS = ("URLDownloader", "URLDownloaderPython")


def downloader_step(step: Any) -> bool:
    """Whether a receipt step is a download: a known downloader, or a step whose output has a
    `pathname` beside one of URLDownloader's own variables (a shared processor's downloader)."""
    if not isinstance(step, dict) or not isinstance(step.get("Output"), dict):
        return False
    output = step["Output"]
    processor = str(step.get("Processor", "")).rpartition("/")[2]
    if processor in DOWNLOADER_PROCESSORS:
        return True
    return "pathname" in output and (DOWNLOAD_SUMMARY in output or "download_changed" in output)


def summary_path(summary: Any) -> str:
    """The file a step's `url_downloader_summary_result` names: `data.download_path`."""
    data = summary.get("data") if isinstance(summary, dict) else None
    return str(data.get("download_path", "")) if isinstance(data, dict) else ""


def receipt_download_bytes(receipt_path: str) -> Optional[int]:
    """Bytes a `.download --check` downloaded, from its receipt; None for no receipt, no
    downloader step in it, or a downloaded file no longer there to size."""
    if not receipt_path:
        return None
    try:
        with open(receipt_path, "rb") as handle:
            steps = plistlib.load(handle)
    # binary_version's copy of dtcommon.PLIST_READ_ERRORS: this module cannot import dtcommon.
    except binary_version.PLIST_READ_ERRORS:
        return None
    total: Optional[int] = None
    for step in steps if isinstance(steps, list) else []:
        if not downloader_step(step):
            continue
        output = step["Output"]
        summary = output.get(DOWNLOAD_SUMMARY)
        # Falsy variables are left out of a receipt, so no summary and no `download_changed`
        # is an unchanged download; `download_changed` alone is an older autopkg's new file.
        if not summary and not output.get("download_changed"):
            total = total or 0
            continue
        size = file_size(summary_path(summary) or str(output.get("pathname", "")))
        # The downloader's own `file_size`, for a file pruned or moved since: what it received.
        stated = output.get("file_size")
        size = size if size is not None else (stated if isinstance(stated, int) else None)
        if size is None:
            return None
        total = (total or 0) + size
    return total
