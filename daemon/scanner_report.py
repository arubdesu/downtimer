"""A malware scanner's verdicts on downloads, from a report the operator's own processor writes.

Opt-in and off by default: nothing here runs until `AutopkgScannerReportPath` names a file. The
lookup itself, against VirusTotal or ReversingLabs with the organization's key, belongs to an
AutoPkg processor the operator runs where a credential and the network already live; downtimer
reads its report offline and never holds a key (T13, *The credential*). That processor is the
operator's to build; this module is only the reading side and the format it reads.

The report, JSON, schema 1:

    {"schema": 1, "scanner": "<name>", "generated_utc": "<utc stamp>",
     "verdicts": {"<sha256>": {"verdict": "clean" | "detected" | "unknown",
                               "checked_utc": "<utc stamp>", "detections": <int>,
                               "engines": <int>, "link": "<url>"}}}

A sha256 the report does not name was never submitted, so no engine looked at it: that is
`not submitted`, shown as unknown and never as clean (rule 2). `unknown` is the scanner's own
answer for a file it has no record of. A report that does not read makes every verdict unknown,
and says why.
"""

import os
from typing import Any, Dict, Mapping, Tuple

import artifacts

SCHEMA = 1
VERDICT_CLEAN = "clean"
VERDICT_DETECTED = "detected"
VERDICT_UNKNOWN = "unknown"
VERDICT_NOT_SUBMITTED = "not submitted"
VERDICT_UNREAD = "report not read"
VERDICTS = (VERDICT_CLEAN, VERDICT_DETECTED, VERDICT_UNKNOWN)


def load(path: str) -> Tuple[Dict[str, Dict[str, Any]], str]:
    """(sha256 -> verdict record, why the report did not read). An unset path reads nothing."""
    if not path:
        return {}, ""
    document, error = artifacts.load(os.path.expanduser(path), SCHEMA)
    if error:
        return {}, error
    found = document.get("verdicts")
    if not isinstance(found, dict):
        return {}, "{} has no verdicts object".format(path)
    # A dict comprehension: each well-formed entry under its lowercased sha256.
    return {
        str(digest).lower(): entry
        for digest, entry in found.items()
        if isinstance(entry, dict) and str(entry.get("verdict", "")) in VERDICTS
    }, ""


def verdict(verdicts: Mapping[str, Mapping[str, Any]], unread: str, digest: str) -> str:
    """One release's verdict: clean, detected, unknown, not submitted, or report not read."""
    if unread:
        return VERDICT_UNREAD
    entry = verdicts.get(digest.lower())
    return str(entry.get("verdict")) if entry else VERDICT_NOT_SUBMITTED
