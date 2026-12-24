"""Whole daemon records for tests that care about a few of their fields.

A test names the fields it is about and the builder fills the rest, so the record handed to the
daemon is the TypedDict the daemon declares and both type checkers can check the call against. A
default is the value a missing key read as before the record was whole: empty for most, and True
for `recipe_available`, because `cli_tools` reads an absent one as available. A default that
differs from that would change what a test proves without changing a line of it.
"""

from typing import Dict, List, Optional, Set

import app_provenance
import checks_autopkg
import cli_tools
import munki_managed
import recipe_index


def cli_tool(
    name: str = "",
    path: str = "",
    version: str = "",
    version_source: str = "",
    module: str = "",
    recipe: str = "",
    install_recipe: str = "",
    recipe_types: Optional[List[str]] = None,
    self_update: str = "",
    signing: str = "",
    aliases: Optional[List[str]] = None,
    other_copies: Optional[List[Dict[str, str]]] = None,
    os_bundled_at: str = "",
    os_bundled_version: str = "",
    path_precedence: int = 0,
    installable_types: Optional[List[str]] = None,
    buildable_types: Optional[List[str]] = None,
    recipe_available: bool = True,
    recipe_note: str = "",
    upstream_version: str = "",
    currency: str = "",
    upstream_refused: str = "",
    upstream_carried_from_utc: str = "",
    receipt_refused: str = "",
    receipt_package: str = "",
    upstream_source: str = "",
    upstream_unread: str = "",
    owner: str = "",
    recipe_match: str = "",
    manager: Optional[cli_tools.ManagerTree] = None,
    architectures: Optional[List[str]] = None,
) -> cli_tools.CliTool:
    return {
        "name": name,
        "path": path,
        "version": version,
        "version_source": version_source,
        "module": module,
        "recipe": recipe,
        "install_recipe": install_recipe,
        "recipe_types": list(recipe_types or []),
        "self_update": self_update,
        "signing": signing,
        "aliases": list(aliases or []),
        "other_copies": list(other_copies or []),
        "os_bundled_at": os_bundled_at,
        "os_bundled_version": os_bundled_version,
        "path_precedence": path_precedence,
        "installable_types": list(installable_types or []),
        "buildable_types": list(buildable_types or []),
        "recipe_available": recipe_available,
        "recipe_note": recipe_note,
        "upstream_version": upstream_version,
        "currency": currency,
        "upstream_refused": upstream_refused,
        "upstream_carried_from_utc": upstream_carried_from_utc,
        "receipt_refused": receipt_refused,
        "receipt_package": receipt_package,
        "download_identifier": "",
        "upstream_source": upstream_source,
        "upstream_unread": upstream_unread,
        "upstream_memo_utc": "",
        "owner": owner,
        "recipe_match": recipe_match,
        "manager": manager,
        "architectures": list(architectures or []),
    }


def map_entry(
    app: str = "",
    path: str = "",
    bundle_id: str = "",
    installed_version: str = "",
    state: str = "",
    recipe: str = "",
    recipe_identifier: str = "",
    recipe_note: str = "",
    install_target: str = "",
    install_target_note: str = "",
    repo: str = "",
    repo_configured: bool = False,
    available_types: Optional[List[str]] = None,
    confidence: str = "",
    approved: Optional[bool] = None,
    override_path: str = "",
    override_identifier: str = "",
    trusted: bool = False,
    download_repo: str = "",
    download_recipe: str = "",
    usage: str = "",
    days_idle: Optional[int] = None,
    days_until_unused: Optional[int] = None,
    architectures: Optional[List[str]] = None,
) -> checks_autopkg.MapEntry:
    return {
        "app": app,
        "path": path,
        "bundle_id": bundle_id,
        "installed_version": installed_version,
        "state": state,
        "recipe": recipe,
        "recipe_identifier": recipe_identifier,
        "recipe_note": recipe_note,
        "install_target": install_target,
        "install_target_note": install_target_note,
        "repo": repo,
        "repo_configured": repo_configured,
        "available_types": list(available_types or []),
        "confidence": confidence,
        "approved": approved,
        "override_path": override_path,
        "override_identifier": override_identifier,
        "trusted": trusted,
        "download_repo": download_repo,
        "download_recipe": download_recipe,
        "usage": usage,
        "days_idle": days_idle,
        "days_until_unused": days_until_unused,
        "architectures": list(architectures or []),
    }


def managed_index(
    available: bool = True,
    reason: str = "",
    item_count: int = 0,
    mapped_paths: Optional[Set[str]] = None,
    mapped_names: Optional[Set[str]] = None,
    unmapped_items: Optional[List[str]] = None,
    catalog_source: str = "",
    fallback_report: str = "",
    fallback_age_hours: float = 0.0,
    receipt_ids: Optional[Set[str]] = None,
    receipt_ids_read: bool = False,
    catalog_receipt_ids: Optional[Set[str]] = None,
) -> munki_managed.ManagedIndex:
    return {
        "available": available,
        "reason": reason,
        "item_count": item_count,
        "mapped_paths": set(mapped_paths or set()),
        "mapped_names": set(mapped_names or set()),
        "unmapped_items": list(unmapped_items or []),
        "catalog_source": catalog_source,
        "fallback_report": fallback_report,
        "fallback_age_hours": fallback_age_hours,
        "receipt_ids": set(receipt_ids or set()),
        "receipt_ids_by_item": {},
        "receipt_ids_read": receipt_ids_read,
        "catalog_receipt_ids": set(catalog_receipt_ids or set()),
        "last_run": None,
    }


def recipe_option(
    identifier: str,
    shortname: str,
    recipe_type: str,
    repo: str,
    repo_configured: bool,
) -> recipe_index.RecipeOption:
    return {
        "identifier": identifier,
        "shortname": shortname,
        "recipe_type": recipe_type,
        "repo": repo,
        "repo_configured": repo_configured,
    }


def provenance_index(
    available: bool = True,
    reason: str = "",
    authorities: Optional[Dict[str, str]] = None,
    teams: Optional[Dict[str, str]] = None,
    restricted: Optional[Set[str]] = None,
    platform: Optional[Set[str]] = None,
    adhoc: Optional[Set[str]] = None,
    unreadable_paths: Optional[Set[str]] = None,
    receipts: Optional[Set[str]] = None,
    in_house_teams: Optional[Set[str]] = None,
    unreadable: Optional[List[str]] = None,
    updaters: Optional[Dict[str, str]] = None,
    sparkle_feeds: Optional[Dict[str, str]] = None,
    architectures: Optional[Dict[str, List[str]]] = None,
    requires_native: Optional[Set[str]] = None,
    web_apps: Optional[Dict[str, str]] = None,
) -> app_provenance.ProvenanceIndex:
    return {
        "available": available,
        "reason": reason,
        "authorities": dict(authorities or {}),
        "teams": dict(teams or {}),
        "restricted": set(restricted or set()),
        "platform": set(platform or set()),
        "adhoc": set(adhoc or set()),
        "unreadable_paths": set(unreadable_paths or set()),
        "receipts": set(receipts or set()),
        "in_house_teams": set(in_house_teams or set()),
        "unreadable": list(unreadable or []),
        "updaters": dict(updaters or {}),
        "sparkle_feeds": dict(sparkle_feeds or {}),
        "architectures": dict(architectures or {}),
        "requires_native": set(requires_native or set()),
        "web_apps": dict(web_apps or {}),
    }
