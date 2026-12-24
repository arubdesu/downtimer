#!/usr/bin/env managed_python3
"""How much of a running check is left, published while it runs rather than after it.

A light is a flashing square and nothing else until it lands, and the operator's question
during a long run is not *what is wrong* but *is this still working*. Light 3 answered that
badly: ninety-seven seconds passed between two log lines with nothing written in between, and
from outside a stage that reports when it finishes is indistinguishable from one that hung.

So the loops that cost seconds each publish a count as they go. One file per light, because
the three lights are three processes and a shared file would need a lock to do what three
atomic replaces do for free. The file is removed when the light finishes, so its presence
means *running* and its absence means *nothing to say*.

Progress is never evidence. Nothing reads it to decide a verdict, no artifact is derived from
it, and a missing or stale file changes no answer - it only costs the reader a number.
"""

import os
from typing import Dict, Optional

import artifacts
import dtcommon

PROGRESS_SCHEMA = 1
# Named per light rather than per stage: a light runs its stages in sequence, so the newest
# write is the only one worth having, and a stage that never starts leaves nothing behind.
FILENAME_TEMPLATE = "progress-{}.json"
# A reader ignores anything older than this. A process killed mid-stage leaves its file behind,
# and a count that stopped moving an hour ago must not read as work in flight. Generous against
# the slowest single item measured - one `autopkg run --check` against a cold cache.
FRESH_SECONDS = 180


def path_for(support_dir: str, light: str) -> str:
    """Where one light's progress lives."""
    return os.path.join(support_dir, FILENAME_TEMPLATE.format(light))


def publish(support_dir: str, light: str, stage: str, done: int, total: int) -> None:
    """Record that `done` of `total` items in `stage` are finished.

    Silent on failure and deliberately so: this is the one artifact whose whole purpose is to
    be nice to have. A light that cannot write its progress still has to produce its verdict,
    and a log line per failed write during a stage that writes once per item would be its own
    small denial of service.
    """
    if not support_dir:
        return
    artifacts.publish(
        path_for(support_dir, light),
        PROGRESS_SCHEMA,
        {
            "light": light,
            "stage": stage,
            "done": done,
            "total": total,
        },
    )


def clear(support_dir: str, light: str) -> None:
    """Remove one light's progress, whatever state it was in.

    Called when the light finishes, including when it fails: a verdict is on screen by then,
    and a count left behind beside it would claim work is still running.
    """
    if not support_dir:
        return
    try:
        os.unlink(path_for(support_dir, light))
    except OSError:
        pass


def read(support_dir: str, light: str) -> Optional[Dict[str, object]]:
    """One light's progress, or None when there is none worth showing.

    Used by the tests and by anything on this side that wants the number; the app reads the
    same file for itself. Staleness is enforced here rather than by the caller, because the
    caller has no way to tell a slow stage from an abandoned one.
    """
    document, error = artifacts.load(path_for(support_dir, light), PROGRESS_SCHEMA)
    if error:
        return None
    # `generated_utc` is stamped by `artifacts.publish` on every write, so a second field
    # saying the same thing would only be a chance for the two to disagree.
    age = dtcommon.age_seconds(str(document.get("generated_utc", "")))
    if age is None or age > FRESH_SECONDS:
        return None
    return document
