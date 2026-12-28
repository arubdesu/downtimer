"""Whether autopkg will run each override, from the hashes its trust info recorded.

`autopkg make-override` and `autopkg update-trust-info` record, in the override's
`ParentRecipeTrustInfo`, a SHA-256 of every parent recipe, every non-core processor and every
PkgCreator script the override runs. Before every `autopkg run`, autopkg hashes those files again
and refuses the override, printing *Failed local trust verification*, when any one differs. So a
`git pull` in a recipe repo can make every command that runs an override fail, and nothing on
disk says so until somebody runs one: on 2026-12-15 the handed-over
`autopkg run local.install.AppleGit` failed that way, six weeks after its parent changed.

**Hashed here, not asked of autopkg.** `autopkg verify-trust-info` is the authority, but it
loads each recipe chain and runs git three times per file for the commit hash it also records:
measured on 2026-12-18, four overrides took 5.9s and all 27 on the development Mac about 45s
(2026-12-15). Hashing the recorded files took 18ms for all 27 and named the same three overrides
autopkg failed, with the same parent recipes. autopkg's own comparison reports a mismatch only
for a SHA-256 (the git hash is kept for the diff it prints), so a differing SHA-256 here is a
refusal there.

**What a match does not prove.** The files are the ones the trust info names, at the paths it
recorded. autopkg hashes the files a parent identifier resolves to now, so a parent that moved to
another repo with other contents, or a processor found in another directory, is not seen here.
That is why a match is `matches`, never a verified pass, and why the row's command is
`verify-trust-info` itself. A file the trust info names that is not on disk, or will not read, is
unknown, as is a YAML override, whose trust info the daemon cannot parse (rule 2): unknown is
neither a refusal nor a pass.

An override with no trust info at all is run by autopkg without verification, unless its
`FAIL_RECIPES_WITHOUT_TRUST_INFO` preference is set, which is not read here; it is counted and
blocks nothing.
"""

import hashlib
import os
import plistlib
import shlex
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, TypedDict

import dtcommon
import resolution_model
import text_keys
from resolution_model import item, make_resolution, shell_argument, shell_command

CATEGORY = "autopkg-overrides"
DIFFERS_KEY = "autopkg-overrides.trust-differs"
UNKNOWN_KEY = "autopkg-overrides.trust-unknown"

STATE_MATCHES = "matches"
STATE_DIFFERS = "differs"
STATE_NO_TRUST_INFO = "no-trust-info"
STATE_UNKNOWN = "unknown"
STATES = (STATE_MATCHES, STATE_DIFFERS, STATE_NO_TRUST_INFO, STATE_UNKNOWN)

# The three tables autopkg's `get_trust_info` writes, and what each entry is called in a row.
SECTIONS = (
    ("parent_recipes", "parent recipe"),
    ("non_core_processors", "processor"),
    ("scripts", "script"),
)
# What autopkg records for a processor it could not find when the override was trusted.
PROCESSOR_NOT_FOUND = "PROCESSOR FILEPATH NOT FOUND"
HASH_CHUNK = 2**16
# Words that end one command in a handed-over line, so `a && autopkg run X` is read per command.
SHELL_SEPARATORS = ("&&", "||", ";", "|")
# Begins the sentence `mark_refused` adds to a row's note, and how it knows it already did.
REFUSED_NOTE_LEAD = "autopkg refuses to run "


class Verdict(TypedDict):
    """One override, and whether autopkg would run it as far as its recorded hashes say."""

    path: str
    identifier: str
    # `<Base>.<type>`, the name a person reads and the name a command may use.
    stem: str
    state: str
    # Each recorded file that differs, as "parent recipe <identifier>"; empty unless `differs`.
    differs: List[str]
    # Why the state is `unknown`, else "".
    unknown: str


def survey(override_dirs: Sequence[str]) -> List[Verdict]:
    """A verdict for every override autopkg resolves by name, the first directory winning."""
    found = resolution_model.index_override_stems(list(override_dirs))
    return [verdict_of(path, identifier) for path, identifier in sorted(found.values())]


def verdict_of(path: str, identifier: str = "") -> Verdict:
    """Compare one override's recorded hashes with the files on disk now."""
    verdict: Verdict = {
        "path": path,
        "identifier": identifier,
        "stem": resolution_model.override_stem(os.path.basename(path)),
        "state": STATE_UNKNOWN,
        "differs": [],
        "unknown": "",
    }
    if path.endswith(resolution_model.YAML_SUFFIX):
        verdict["unknown"] = "a YAML override, whose trust info is not parsed here"
        return verdict
    try:
        with open(path, "rb") as handle:
            recipe = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as read_error:
        verdict["unknown"] = "it was not read ({})".format(type(read_error).__name__)
        return verdict
    if not isinstance(recipe, dict):
        verdict["unknown"] = "it is not a recipe dictionary"
        return verdict
    verdict["identifier"] = verdict["identifier"] or str(recipe.get("Identifier", ""))
    trust = recipe.get("ParentRecipeTrustInfo")
    if trust is None:
        verdict["state"] = STATE_NO_TRUST_INFO
        return verdict
    if not isinstance(trust, dict):
        verdict["unknown"] = "its ParentRecipeTrustInfo is not a dictionary"
        return verdict
    differs: List[str] = []
    unknown: List[str] = []
    for section, noun in SECTIONS:
        entries = trust.get(section, {})
        if not isinstance(entries, dict):
            unknown.append("its {} table is not a dictionary".format(section))
            continue
        for name, entry in sorted(entries.items()):
            outcome = compare_entry(entry)
            label = "{} {}".format(noun, name)
            if outcome == STATE_DIFFERS:
                differs.append(label)
            elif outcome != STATE_MATCHES:
                unknown.append("{} {}".format(label, outcome))
    # One differing file is enough: autopkg refuses on the first mismatch it lists, whatever the
    # files beside it could not be compared.
    if differs:
        verdict["state"] = STATE_DIFFERS
        verdict["differs"] = differs
    elif unknown:
        verdict["unknown"] = "; ".join(unknown)
    else:
        verdict["state"] = STATE_MATCHES
    return verdict


def compare_entry(entry: Any) -> str:
    """`matches`, `differs`, or why one recorded file could not be compared."""
    if not isinstance(entry, dict) or not isinstance(entry.get("sha256_hash"), str):
        return "has no recorded SHA-256"
    recorded = str(entry["sha256_hash"])
    path = os.path.expanduser(str(entry.get("path") or ""))
    if not path:
        if recorded == PROCESSOR_NOT_FOUND:
            return "was not found when the override was trusted"
        return "has no recorded path"
    if not os.path.isfile(path):
        # Not `differs`: autopkg hashes wherever the identifier resolves now, which may be a
        # moved copy with the same contents, so a missing file here settles nothing.
        return "is not at its recorded path {}".format(path)
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            # iter() with a sentinel: read fixed chunks until read() returns b"".
            for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
                digest.update(chunk)
    except OSError as read_error:
        return "was not read ({})".format(type(read_error).__name__)
    return STATE_MATCHES if digest.hexdigest() == recorded else STATE_DIFFERS


def refused(verdicts: Iterable[Verdict]) -> List[Verdict]:
    """The overrides autopkg would refuse to run, by name."""
    # A generator of the refused verdicts, sorted case-blind by the name a person reads.
    return sorted(
        (verdict for verdict in verdicts if verdict["state"] == STATE_DIFFERS),
        key=lambda verdict: verdict["stem"].lower(),
    )


def unknowns(verdicts: Iterable[Verdict]) -> List[Verdict]:
    """The overrides whose trust could not be compared, by name."""
    # As `refused`, for the verdicts not compared.
    return sorted(
        (verdict for verdict in verdicts if verdict["state"] == STATE_UNKNOWN),
        key=lambda verdict: verdict["stem"].lower(),
    )


def autopkg_name(verdict: Verdict) -> str:
    """What a command hands autopkg for this override: its identifier, else its path."""
    return verdict["identifier"] or verdict["path"]


def describe(verdicts: Sequence[Verdict]) -> List[str]:
    """Light 3's detail lines: every state counted, each refusal and unknown named."""
    # A dict comprehension: every state, so each is counted even at zero.
    by_state = {state: [v for v in verdicts if v["state"] == state] for state in STATES}
    lines = [
        "override trust: {} compared by hash, {} autopkg refuses, {} not compared, {} without "
        "trust info".format(
            len(by_state[STATE_MATCHES]),
            len(by_state[STATE_DIFFERS]),
            len(by_state[STATE_UNKNOWN]),
            len(by_state[STATE_NO_TRUST_INFO]),
        )
    ]
    for verdict in refused(verdicts):
        lines.append(
            "  {} refused: {} changed".format(verdict["stem"], ", ".join(verdict["differs"]))
        )
    for verdict in unknowns(verdicts):
        lines.append("  {} not compared: {}".format(verdict["stem"], verdict["unknown"]))
    return lines


def failures(verdicts: Sequence[Verdict]) -> List[dtcommon.LightFailure]:
    """The one reason light 3 fails for overrides autopkg refuses; unknown fails nothing."""
    found = refused(verdicts)
    if not found:
        return []
    return [
        dtcommon.failure(
            "override_trust_differs",
            "{} autopkg refuses to run until {} trusted again: {}".format(
                dtcommon.counted(len(found), "override"),
                dtcommon.plural_form(len(found), "it is", "they are"),
                ", ".join(verdict["stem"] for verdict in found),
            ),
            category=CATEGORY,
            count=len(found),
        )
    ]


def refused_item(verdict: Verdict) -> resolution_model.ResolutionItem:
    """A refused override's item: `verify-trust-info -vv` as its command, to read the change
    first, and `update-trust-info` as its `retrust_command`, the step after it.

    The review stays the command and the re-trust the second step (decision *An override autopkg
    refuses on trust blocks light 3, and every finding that runs it says so*): handed over first,
    the re-trust would be pasted before the diff it accepts was read.
    """
    name = shell_argument(autopkg_name(verdict))
    made = item(
        verdict["stem"], verdict["path"], shell_command("autopkg verify-trust-info -vv", name)
    )
    made["retrust_command"] = shell_command("autopkg update-trust-info", name)
    return made


def resolve(
    verdicts: Sequence[Verdict], withheld: bool = False, note: str = ""
) -> List[resolution_model.Resolution]:
    """The refused overrides, blocking, and the ones not compared, reported only.

    `withheld` is light 3's degraded mode with autopkg missing: nothing autopkg-shaped blocks then,
    as the other override rows do not. `note` is `override_munki.note`, said once, on the first
    row: which overrides were set aside for munki, or that its list could not be read.
    """
    rows: List[resolution_model.Resolution] = []
    found = refused(verdicts)
    if found:
        rows.append(
            make_resolution(
                category=CATEGORY,
                tier=resolution_model.TIER_READ_OUTPUT,
                blocks_light=False if withheld else None,
                key=DIFFERS_KEY,
                walkthrough="retrust-override",
                detail=(
                    "Each override records a hash of every parent recipe, processor and script it "
                    "runs, and autopkg refuses to run it, with *Failed local trust verification*, "
                    "while one of those files differs. Every `autopkg run` through these fails, "
                    "including the commands other rows hand over for them: "
                    + "; ".join(
                        "{}: {} changed".format(verdict["stem"], ", ".join(verdict["differs"]))
                        for verdict in found
                    )
                    + "."
                ),
                count=len(found),
                items=[refused_item(verdict) for verdict in found],
                command_note=(
                    "Each command shows what changed since the override was trusted, with the git "
                    "diff and log where its recipe repo has them. Read it, and when you accept the "
                    "change, trust the override again with the second command under it. "
                    "Re-trusting without reading the diff defeats the check, which exists so "
                    "a changed parent cannot run code nobody reviewed. Re-check This hashes the "
                    "files again."
                    + (
                        " autopkg is missing and degraded checks are on, so this blocks nothing "
                        "until it is installed."
                        if withheld
                        else ""
                    )
                ),
            )
        )
    unread = unknowns(verdicts)
    if unread:
        rows.append(
            make_resolution(
                category=CATEGORY,
                tier=resolution_model.TIER_PER_ITEM,
                blocks_light=False,
                key=UNKNOWN_KEY,
                walkthrough="retrust-override",
                detail=(
                    "Whether autopkg would run these was not established, so they block nothing "
                    "and are not known to be trusted either: "
                    + "; ".join(
                        "{}: {}".format(verdict["stem"], verdict["unknown"]) for verdict in unread
                    )
                    + "."
                ),
                count=len(unread),
                items=[
                    item(
                        verdict["stem"],
                        verdict["path"],
                        shell_command(
                            "autopkg verify-trust-info -vv", shell_argument(autopkg_name(verdict))
                        ),
                    )
                    for verdict in unread
                ],
                command_note=(
                    "Each command asks autopkg itself, which resolves every parent as a run does."
                ),
            )
        )
    if rows and note:
        rows[0]["detail"] = "{} {}.".format(rows[0]["detail"], note[0].upper() + note[1:])
    return rows


def refused_names(verdicts: Iterable[Verdict]) -> Dict[str, Verdict]:
    """Every name autopkg resolves to a refused override: its stem, file name, identifier, path."""
    names: Dict[str, Verdict] = {}
    for verdict in refused(verdicts):
        for name in (
            verdict["stem"],
            os.path.basename(verdict["path"]),
            verdict["identifier"],
            verdict["path"],
        ):
            if name:
                names[name] = verdict
    return names


def runs_through(command: str, names: Mapping[str, Verdict]) -> List[Verdict]:
    """The refused overrides an `autopkg run` in `command` names, in the order it names them."""
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    found: List[Verdict] = []
    running = False
    for index, word in enumerate(words):
        if word in SHELL_SEPARATORS:
            running = False
        elif word == "run" and index and os.path.basename(words[index - 1]) == "autopkg":
            running = True
        elif running:
            verdict = names.get(word) or names.get(os.path.expanduser(word))
            if verdict is not None and verdict not in found:
                found.append(verdict)
    return found


def mark_refused(rows: Sequence[MutableMapping[str, Any]], verdicts: Iterable[Verdict]) -> None:
    """Say on every row whose command runs a refused override that the command will fail.

    A row's own blocking is left as it was: the install it hands over is still the work, and it
    becomes possible once the override is trusted again. Idempotent, because a re-check merges
    rows that a report build already marked.
    """
    found = refused(verdicts)
    names = refused_names(found)
    if not names:
        return
    # The trust row's own title, so the note names the row a person goes to.
    trust_title = text_keys.title_text(DIFFERS_KEY, len(found))
    for row in rows:
        if row.get("title_key") == DIFFERS_KEY:
            continue
        commands = [str(row.get("command", ""))] + [
            str(entry.get("command", "")) for entry in row.get("items", [])
        ]
        hit: List[Verdict] = []
        for command in commands:
            hit += [verdict for verdict in runs_through(command, names) if verdict not in hit]
        note = str(row.get("command_note", ""))
        if not hit or note.startswith(REFUSED_NOTE_LEAD):
            continue
        row["command_note"] = (
            "{}{} until {} trusted again, so a command here that runs {} fails: see *{}* under "
            "Overrides.{}".format(
                REFUSED_NOTE_LEAD,
                ", ".join(verdict["stem"] for verdict in hit),
                dtcommon.plural_form(len(hit), "it is", "they are"),
                dtcommon.plural_form(len(hit), "it", "them"),
                trust_title,
                " " + note if note else "",
            )
        )
