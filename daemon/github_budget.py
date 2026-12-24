"""Light 3's GitHub budget: which of its asks reach GitHub, how often, and when none do at all.

GitHub allows 60 anonymous API calls an hour from one address, and light 3's GitHub-backed asks
share that with the Git light's fork check and with every other program behind the same address.
Three rules keep light 3 inside it (decision *A GitHub-backed check is asked at most every six
hours, and not at all while GitHub's limit stands*):

  interval   a recipe check whose recipe asks GitHub is run at most every
             MIN_GITHUB_REASK_SECONDS; inside that, its last measured verdict is kept, dated
  reset      a reset the fork check recorded for a refusal closes every GitHub-backed ask until
             that moment passes
  refusal    the first refusal light 3 itself sees closes them for the rest of the run

A kept answer is never a fresh one: each says when it was measured and why it was not asked
again, and a kept `current` is never counted as confirmed.

Which asks are GitHub-backed is read from what autopkg recorded, not guessed from a recipe's name:
a receipt in the private cache lists every processor that ran, so one naming
GitHubReleasesInfoProvider is a recipe that asks GitHub. With no receipt there is no earlier
measurement to keep either, so the ask runs, as it would have without this module.

A leaf: it imports nothing of the daemon's but dtcommon, so cli_tools can import it.
"""

import glob
import os
import plistlib
import threading
import time
from typing import Optional, Sequence, TypedDict

import dtcommon

# Six hours against light 3's three-hour launchd interval: every other scheduled run asks, and
# a manual re-scan in between asks nothing GitHub-backed. launchd counts the interval from the
# last run's exit and the splay comes after the start, so two scheduled runs later is always at
# least six hours past the last measurement.
MIN_GITHUB_REASK_SECONDS = 6 * 60 * 60
GITHUB_PROCESSOR = "GitHubReleasesInfoProvider"
# What a refusal, a kept figure and a refused recipe check are marked with in artifacts and rows;
# cli_tools restates it as GITHUB_RATE_LIMIT_NOTE. github_forks starts a refusal's stop with it,
# which is how a recorded reset is told apart from the fork check's own reserve.
RATE_LIMIT_NOTE = "GitHub rate limit"
# Every reason an ask was skipped starts so, which is how a row tells it from a refusal autopkg
# printed and says "not asked" rather than "GitHub refused".
NOT_ASKED = "not asked"
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class Gate(TypedDict):
    """One light-3 run's view of GitHub's limit, shared by every stage that asks GitHub."""

    # GitHub's reset as the fork check recorded it after a refusal; 0 when none is in the future.
    reset_epoch: int
    # The first refusal this run saw, "" until one.
    refusal: str
    # Workers of several stages write `refusal`; the lock keeps the first one.
    lock: threading.Lock


def open_gate(limit: object, now: Optional[float] = None) -> Gate:
    """This run's gate, closed until a reset in `limit` when that stop was a refusal.

    `limit` is github-forks.json's `limit`. A stop for the fork check's reserve is not a refusal:
    that budget was kept for light 3, and honoring it would leave it unspent.
    """
    moment = time.time() if now is None else now
    reset = limit.get("reset_epoch") if isinstance(limit, dict) else None
    detail = str(limit.get("detail") or "") if isinstance(limit, dict) else ""
    refused = isinstance(reset, int) and reset > moment and detail.startswith(RATE_LIMIT_NOTE)
    return {
        "reset_epoch": reset if refused and isinstance(reset, int) else 0,
        "refusal": "",
        "lock": threading.Lock(),
    }


def closed_note(gate: Optional[Gate], now: Optional[float] = None) -> str:
    """Why a GitHub-backed ask is not made now, or "" when it may be. No gate never closes."""
    if gate is None:
        return ""
    moment = time.time() if now is None else now
    if gate["reset_epoch"] > moment:
        return "{} until {} ({})".format(NOT_ASKED, stamp(gate["reset_epoch"]), RATE_LIMIT_NOTE)
    with gate["lock"]:
        refusal = gate["refusal"]
    if refusal:
        return "{}: GitHub refused an earlier ask this run ({})".format(NOT_ASKED, RATE_LIMIT_NOTE)
    return ""


def note_refusal(gate: Optional[Gate], refusal: str) -> None:
    """Close the gate for the rest of the run on the first refusal; later ones change nothing."""
    if gate is None or not refusal:
        return
    with gate["lock"]:
        first = not gate["refusal"]
        if first:
            gate["refusal"] = refusal
    if first:
        dtcommon.log(
            "github: refused ({}); no GitHub-backed ask for the rest of this run".format(
                refusal[:120]
            )
        )


def interval_note(measured_utc: str, now: Optional[float] = None) -> str:
    """Why a measurement this recent is kept rather than asked for, or "" when it is due.

    An unparsable or empty stamp is due: nothing dated it, so nothing says it is recent.
    """
    measured = dtcommon.parse_utc_stamp(measured_utc)
    if measured is None:
        return ""
    moment = time.time() if now is None else now
    due = measured.timestamp() + MIN_GITHUB_REASK_SECONDS
    if moment >= due:
        return ""
    return "{}: GitHub-backed, asked at most every {}h, next after {}".format(
        NOT_ASKED, MIN_GITHUB_REASK_SECONDS // 3600, stamp(int(due))
    )


def carried_because(refusal: str, refused_text: str) -> str:
    """The clause beside a kept figure: the skip's own reason, or `refused_text` for a refusal."""
    return refusal if refusal.startswith(NOT_ASKED) else refused_text


def stamp(epoch: int) -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime(epoch))


def receipts_name_github(receipt_paths: Sequence[str]) -> bool:
    """Whether any of these autopkg receipts lists a GitHubReleasesInfoProvider step.

    Every receipt is read, not only the newest: a run GitHub refused fails inside that step, and
    autopkg records a step only once it finishes, so the refused run's receipt omits it. A shared
    processor is recorded as `<recipe id>/<name>`, so the name is compared after the last slash.
    """
    for path in receipt_paths:
        try:
            with open(path, "rb") as handle:
                steps = plistlib.load(handle)
        except dtcommon.PLIST_READ_ERRORS:
            continue
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            if str(step.get("Processor", "")).rsplit("/", 1)[-1] == GITHUB_PROCESSOR:
                return True
    return False


def recipe_uses_github(cache_dir: str, identifier: str) -> bool:
    """Whether a recipe run by identifier asked GitHub, from its receipts in `cache_dir`."""
    if not cache_dir or not identifier:
        return False
    pattern = os.path.join(glob.escape(cache_dir), glob.escape(identifier), "receipts", "*.plist")
    return receipts_name_github(sorted(glob.glob(pattern)))


def download_uses_github(cache_dir: str, receipt_stem: str) -> bool:
    """Whether a `<name>.download` ask asked GitHub, from receipts named for `<name>`.

    autopkg names a receipt for its recipe argument minus the last extension, under an
    identifier the command line does not name, so every identifier's receipts are searched, as
    download_versions.check_receipt searches them.
    """
    if not cache_dir or not receipt_stem:
        return False
    pattern = os.path.join(
        glob.escape(cache_dir), "*", "receipts", glob.escape(receipt_stem) + "-receipt-*.plist"
    )
    return receipts_name_github(sorted(glob.glob(pattern)))
