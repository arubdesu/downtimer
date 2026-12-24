#!/usr/bin/env managed_python3
"""Write the daemon's text keys and their English into the app's String Catalog, or check them.

`daemon/text_keys.py` owns every finding title and failure reason the daemon writes, by key,
with its English. The app renders a keyed title or reason from its catalog,
`app/Sources/Downtimer/Resources/Localizable.xcstrings`, and falls back to the daemon's English
when the catalog has no entry. This copies `text_keys.catalog_entries()` into the catalog as
manually managed entries, each marked with `COMMENT` and recognized by `COMMENT_PREFIX`: a
counted message gets `one` and `other` plural variations with `%lld` for the count, any other a
single value. Entries carrying the marker that the daemon no longer has are removed; every
other entry is left exactly as it was, in its order, and the generated ones follow it sorted by
key. The docs audit runs `--check`.

    python3 tools/text_catalog.py --write
    python3 tools/text_catalog.py --check
"""

import argparse
import json
import os
import sys
from typing import Any, Dict, List

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "daemon"))
import text_keys  # noqa: E402

CATALOG = os.path.join(
    REPO_ROOT, "app", "Sources", "Downtimer", "Resources", "Localizable.xcstrings"
)
# What marks an entry as this tool's, so a later run can remove a key the daemon dropped. Matched
# by its prefix, so rewording the rest of the comment does not orphan the entries it marked.
COMMENT_PREFIX = "Generated from daemon/text_keys.py"
COMMENT = COMMENT_PREFIX + " by tools/text_catalog.py --write; edit the English there."


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="rewrite the catalog's daemon entries")
    mode.add_argument("--check", action="store_true", help="exit 1 when they are stale")
    arguments = parser.parse_args(argv)
    with open(CATALOG) as handle:
        current = handle.read()
    updated = render(json.loads(current))
    if arguments.check:
        if updated != current:
            print(
                "text_keys: the daemon's entries in Localizable.xcstrings are stale; "
                "run python3 tools/text_catalog.py --write",
                file=sys.stderr,
            )
            return 1
        return 0
    with open(CATALOG, "w") as handle:
        handle.write(updated)
    return 0


def render(catalog: Dict[str, Any]) -> str:
    """`catalog` with its generated entries replaced by the daemon's, as Xcode writes the file."""
    strings: Dict[str, Any] = catalog.get("strings", {})
    # A dict comprehension: every entry this tool did not write, in the order it had.
    kept = {
        key: entry
        for key, entry in strings.items()
        if not str(entry.get("comment", "")).startswith(COMMENT_PREFIX)
    }
    for key, title in text_keys.catalog_entries():
        if key in kept:
            raise SystemExit("text_keys: {} is already an app literal in the catalog".format(key))
        kept[key] = entry_for(title)
    catalog["strings"] = kept
    return json.dumps(catalog, indent=2, separators=(",", " : "), ensure_ascii=False) + "\n"


def entry_for(title: text_keys.Title) -> Dict[str, Any]:
    """One catalog entry: plural variations when the count changes the words, else one value."""
    one, other = text_keys.catalog_value(title.one), text_keys.catalog_value(title.other)
    if one == other:
        english: Dict[str, Any] = {"stringUnit": {"state": "translated", "value": other}}
    else:
        english = {
            "variations": {
                "plural": {
                    "one": {"stringUnit": {"state": "translated", "value": one}},
                    "other": {"stringUnit": {"state": "translated", "value": other}},
                }
            }
        }
    return {"comment": COMMENT, "extractionState": "manual", "localizations": {"en": english}}


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
