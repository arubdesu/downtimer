#!/usr/bin/env python3
"""osquery extension exposing Terraform provider pins from .terraform.lock.hcl files.

Stock osquery has no notion of Terraform. Provider versions are a real supply-chain surface -
a provider is arbitrary code fetched from a registry and run with your cloud credentials - and
lock files are the only authoritative record of what a repo actually resolved to.

    osqueryi --extension ./terraform_providers.py
    select name, version, count(distinct project_path) from terraform_providers group by 1, 2;

Classes are mandated here: osquery-python's plugin API is class-based, so this is the framework's
shape rather than a design choice.
"""

import os
import re
import sys
from typing import Any, Dict, Iterator, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import vendor_bootstrap  # noqa: E402

vendor_bootstrap.require_osquery()

import osquery  # noqa: E402  # type: ignore[import-untyped]  # no stubs shipped

TABLE_NAME = "terraform_providers"
LOCK_FILENAME = ".terraform.lock.hcl"
# Default roots. A `search_root` constraint overrides this, which matters because walking every
# home directory is expensive and usually not what the caller wants.
DEFAULT_SEARCH_ROOTS = ("~/Documents", "~/src", "~/git")
# Bounded so a stray symlink or a node_modules tree cannot turn one query into a full-disk walk.
MAX_WALK_DEPTH = 8
SKIP_DIRECTORIES = frozenset({".git", "node_modules", ".terraform", "vendor", ".venv", "venv"})
# provider "registry.terraform.io/hashicorp/aws" { version = "6.40.0" constraints = "~> 6.0" }
PROVIDER_BLOCK = re.compile(r'provider\s+"(?P<source>[^"]+)"\s*\{(?P<body>.*?)\n\}', re.DOTALL)
VERSION_FIELD = re.compile(r'\bversion\s*=\s*"([^"]+)"')
CONSTRAINTS_FIELD = re.compile(r'\bconstraints\s*=\s*"([^"]+)"')
HASH_ENTRY = re.compile(r'"(h1:|zh:)[^"]+"')


@osquery.register_plugin
class TerraformProvidersPlugin(osquery.TablePlugin):
    """One row per provider pin per lock file."""

    def name(self) -> str:
        return TABLE_NAME

    def columns(self) -> List[Any]:
        return [
            osquery.TableColumn(name="user", type=osquery.STRING),
            osquery.TableColumn(name="project_path", type=osquery.STRING),
            osquery.TableColumn(name="lock_file", type=osquery.STRING),
            osquery.TableColumn(name="source", type=osquery.STRING),
            osquery.TableColumn(name="registry", type=osquery.STRING),
            osquery.TableColumn(name="namespace", type=osquery.STRING),
            osquery.TableColumn(name="name", type=osquery.STRING),
            osquery.TableColumn(name="version", type=osquery.STRING),
            osquery.TableColumn(name="constraints", type=osquery.STRING),
            osquery.TableColumn(name="hash_count", type=osquery.INTEGER),
            osquery.TableColumn(name="search_root", type=osquery.STRING),
        ]

    def generate(self, context: Any) -> List[Dict[str, str]]:
        rows: List[Dict[str, str]] = []
        for search_root in resolve_search_roots(context):
            for lock_file in find_lock_files(search_root):
                rows.extend(parse_lock_file(lock_file, search_root))
        return rows


def constraint_values(context: Any, column: str) -> List[str]:
    """Read an equality constraint out of the query context, tolerating shape differences.

    osquery hands the context over Thrift and the exact structure has changed between releases,
    so this stays defensive rather than assuming one shape and raising on another.
    """
    values: List[str] = []
    try:
        constraints = context["constraints"] if isinstance(context, dict) else None
        if not constraints:
            return values
        for constraint in constraints:
            if not isinstance(constraint, dict):
                continue
            if constraint.get("name") != column:
                continue
            for item in constraint.get("list", []) or []:
                expression = item.get("expr") if isinstance(item, dict) else None
                if expression:
                    values.append(str(expression))
    except (TypeError, KeyError, AttributeError):
        return []
    return values


def resolve_search_roots(context: Any) -> List[str]:
    requested = constraint_values(context, "search_root")
    candidates = requested or list(DEFAULT_SEARCH_ROOTS)
    roots: List[str] = []
    for candidate in candidates:
        expanded = os.path.expanduser(candidate)
        if os.path.isdir(expanded):
            roots.append(expanded)
    return roots


def find_lock_files(search_root: str) -> Iterator[str]:
    base_depth = search_root.rstrip(os.sep).count(os.sep)
    for current, directories, files in os.walk(search_root, followlinks=False):
        if current.count(os.sep) - base_depth >= MAX_WALK_DEPTH:
            directories[:] = []
            continue
        directories[:] = [item for item in directories if item not in SKIP_DIRECTORIES]
        if LOCK_FILENAME in files:
            yield os.path.join(current, LOCK_FILENAME)


def parse_lock_file(lock_file: str, search_root: str) -> List[Dict[str, str]]:
    try:
        with open(lock_file, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return []
    owner = file_owner(lock_file)
    project_path = os.path.dirname(lock_file)
    rows: List[Dict[str, str]] = []
    for block in PROVIDER_BLOCK.finditer(text):
        source = block.group("source")
        body = block.group("body")
        registry, namespace, short_name = split_source(source)
        version_match = VERSION_FIELD.search(body)
        constraints_match = CONSTRAINTS_FIELD.search(body)
        rows.append(
            {
                "user": owner,
                "project_path": project_path,
                "lock_file": lock_file,
                "source": source,
                "registry": registry,
                "namespace": namespace,
                "name": short_name,
                "version": version_match.group(1) if version_match else "",
                "constraints": constraints_match.group(1) if constraints_match else "",
                "hash_count": str(len(HASH_ENTRY.findall(body))),
                "search_root": search_root,
            }
        )
    return rows


def split_source(source: str) -> tuple:
    """'registry.terraform.io/hashicorp/aws' -> (registry, namespace, name).

    Private registries appear here too, so the registry host is kept as its own column rather
    than assumed to be registry.terraform.io.
    """
    parts = source.split("/")
    if len(parts) >= 3:
        return parts[0], parts[1], "/".join(parts[2:])
    if len(parts) == 2:
        return "", parts[0], parts[1]
    return "", "", source


def file_owner(path: str) -> str:
    """Owning username, so a query can attribute a lock file to a person on a shared Mac."""
    try:
        import pwd

        return pwd.getpwuid(os.stat(path).st_uid).pw_name
    except (OSError, KeyError, ImportError):
        return ""


if __name__ == "__main__":
    osquery.start_extension(name="terraform_providers", version="1.0.0")
