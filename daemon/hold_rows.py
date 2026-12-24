"""The window's rows for an update light 3 holds: the cooling row, and a blocking row's command.

Reads the `release_hold` light 3 recorded on a CLI tool or a recipe check (`release_holds`) and
decides nothing again. A blocking item whose hold names a kept copy hands over
`autopkg run --pkg <kept copy> <override>`, so the run installs the release that cooled rather
than whatever is newest when it runs. A cooling item is reported in its category's own
non-blocking row with the version, its first sighting and when it starts blocking, and carries
the same command a block would, labeled *install early*: holding a security fix back is never
the point, so the command stays one click away. A withheld item, every installable release
detected by the scanner, has no command.

An app held behind its update service's release (`release_holds.hold_for_service`) is reported
the same way in `self-updating`'s or `recipe-feeds`' own held row. It has no command, because the
app's updater installs it: its *install early* is Open App and the app's own Check for Updates,
and where the service's entry names how to skip a staged rollout, the item says that too.
"""

from typing import Any, Dict, List, Mapping, Optional

import cooldown
import release_holds
import resolution_model
from resolution_model import Resolution, ResolutionItem

RUN_PREFIX = "autopkg run "
PINNED_PREFIX = "autopkg run --pkg "
HELD_PHRASES = {
    cooldown.HELD_COOLING: "still inside its wait",
    cooldown.HELD_GAP: "its last block started less than a wait ago",
    cooldown.HELD_WEEKDAY: "waiting for the next Tuesday or Thursday",
}


def hold_of(entry: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    hold = entry.get(release_holds.HOLD_KEY)
    return hold if isinstance(hold, dict) else None


def pinned_command(command: str, entry: Mapping[str, Any]) -> str:
    """`command` pinned to the hold's kept copy when it is an `autopkg run` and one is named.

    The target is already quoted in `command`, so it is passed on as it is: after `--pkg <file>`
    for a command that already had one, else whatever followed `autopkg run`.
    """
    hold = hold_of(entry)
    kept = str(hold.get("kept_copy") or "") if hold else ""
    if not kept or not command.startswith(RUN_PREFIX):
        return command
    if command.startswith(PINNED_PREFIX):
        target = command.rsplit(" ", 1)[1]
    else:
        target = command[len(RUN_PREFIX) :]
    return resolution_model.shell_command(
        "autopkg run --pkg", resolution_model.shell_argument(kept), target
    )


def describe_hold(hold: Mapping[str, Any]) -> str:
    """The clause an item's name carries: what cools, since when, and when it blocks."""
    parts: List[str] = []
    if hold.get("state") == cooldown.STATE_WITHHELD:
        parts.append(
            "no command: the scanner reported a detection for {}".format(
                ", ".join(hold.get("detected") or []) or "every release a command could install"
            )
        )
    else:
        parts.append(
            "{} first seen here {}".format(
                hold.get("install_version"), hold.get("install_first_seen_utc")
            )
        )
        if hold.get("state") == cooldown.STATE_COOLING:
            parts.append(
                "starts blocking {} ({})".format(
                    hold.get("blocks_from_utc"), HELD_PHRASES.get(str(hold.get("held_by")), "")
                )
            )
        if hold.get("enabled"):
            parts.append("wait " + cooldown.describe_wait(hold))
        if hold.get("newest_version") != hold.get("install_version"):
            parts.append("newest {} still cooling".format(hold.get("newest_version")))
    for restart in hold.get("restarted") or []:
        parts.append(
            "the bytes of {} changed on {} (sha256 was {}), so its wait started again".format(
                restart.get("version"), restart.get("utc"), str(restart.get("from_sha256"))[:12]
            )
        )
    if hold.get("install_early"):
        parts.append("install early: {}".format(hold.get("install_early")))
    if hold.get("scanner"):
        parts.append("scanner: {}".format(hold.get("scanner")))
    if hold.get("detected") and hold.get("state") != cooldown.STATE_WITHHELD:
        parts.append("scanner detection for {}".format(", ".join(hold["detected"])))
    return "; ".join(parts)


def held_item(name: str, path: str, command: str, entry: Mapping[str, Any]) -> ResolutionItem:
    """A cooling or withheld item: the hold's clause, and the command labeled *install early*."""
    hold = hold_of(entry) or {}
    withheld = hold.get("state") == cooldown.STATE_WITHHELD
    made = resolution_model.item(
        "{} ({})".format(name, describe_hold(hold)), path, "" if withheld else command
    )
    if made["command"]:
        made["command_label"] = release_holds.COMMAND_LABEL_INSTALL_EARLY
    return made


HELD_DETAIL = (
    "Each has a release newer than the installed copy that downtimer first saw too recently to "
    "block a light (AutopkgCooldown). The wait is set per recipe from how often it releases, "
    "between 16 and 72 hours; after it, a block starts no sooner than a wait after the last one "
    "and, where the release stays within 72 hours of its first sighting, on a Tuesday or "
    "Thursday. Each item names the release, when downtimer first saw it here, and when it starts "
    "blocking. First seen here is all that was measured: nothing says the release was reviewed or"
    " scanned unless a scanner verdict is named."
)
HELD_NOTE = (
    "Install early: each command installs the release now, before its wait ends, for an update "
    "you want sooner, a security fix among them. Where the release that cooled is not the newest,"
    " the command hands autopkg the kept copy of it with `--pkg`. Nothing here blocks the light; "
    "light 3's next run decides again."
)


def held_cli_row(items: List[ResolutionItem]) -> Resolution:
    """`cli-tools`' non-blocking row for its cooling and withheld tools."""
    return resolution_model.make_resolution(
        category="cli-tools",
        tier=resolution_model.TIER_READ_OUTPUT,
        blocks_light=False,
        actionable=any(entry["command"] for entry in items),
        key="cli-tools.held-cooling",
        detail=HELD_DETAIL,
        count=len(items),
        command_note=HELD_NOTE,
        items=items,
    )


def held_app_row(items: List[ResolutionItem]) -> Resolution:
    """`autopkg-updates`' non-blocking row for its cooling and withheld apps."""
    return resolution_model.make_resolution(
        category="autopkg-updates",
        tier=resolution_model.TIER_READ_OUTPUT,
        blocks_light=False,
        actionable=any(entry["command"] for entry in items),
        key="autopkg-updates.held-cooling",
        detail=HELD_DETAIL,
        count=len(items),
        command_note=HELD_NOTE,
        items=items,
    )


SERVICE_HELD_DETAIL = (
    "Each app's update service names a release newer than the installed copy that downtimer "
    "first saw too recently to block a light (AutopkgCooldown), by the same rules as a recipe's "
    "release. The wait is set per app from how often its service names a new release, between 16"
    " and 72 hours; after it, a block starts no sooner than a wait after the last one and, where "
    "the release stays within 72 hours of its first sighting, on a Tuesday or Thursday. Each item"
    " names the release, when downtimer first saw it here, and when it starts blocking. The "
    "service's own release date is not used."
)
SERVICE_HELD_NOTE = (
    "Install early: Open App and use its own Check for Updates to install the release now, before"
    " its wait ends, for an update you want sooner, a security fix among them. Where an item "
    "names a check that skips the vendor's staged rollout, use that one. Nothing here blocks the "
    "light; light 3's next run decides again."
)


def held_self_updating_row(items: List[ResolutionItem]) -> Resolution:
    """`self-updating`'s non-blocking row for apps held behind their update service."""
    return resolution_model.make_resolution(
        category="self-updating",
        tier=resolution_model.TIER_PER_ITEM,
        blocks_light=False,
        key="self-updating.held-cooling",
        detail=SERVICE_HELD_DETAIL,
        count=len(items),
        command="",
        command_note=SERVICE_HELD_NOTE,
        items=items,
    )


def held_recipe_feeds_row(items: List[ResolutionItem]) -> Resolution:
    """`recipe-feeds`' non-blocking row for recipe-judged apps held behind their update service."""
    return resolution_model.make_resolution(
        category="recipe-feeds",
        tier=resolution_model.TIER_PER_ITEM,
        blocks_light=False,
        key="recipe-feeds.held-cooling",
        detail=SERVICE_HELD_DETAIL,
        count=len(items),
        command="",
        command_note=SERVICE_HELD_NOTE,
        items=items,
    )
