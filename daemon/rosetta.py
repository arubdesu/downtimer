"""Light 3: what would run under Rosetta on this Mac, what closes it, and universal builds an
arm64-only download would replace.

Every app bundle light 3 scans and every command-line tool in the inventory is read for the
architectures of its executable, and nothing is executed. An app's come from Spotlight's
`kMDItemExecutableArchitectures`, asked over the osquery session light 3 already holds, and only
where Spotlight has no value from the provenance helper's `Bundle.executableArchitectures`, which
reads the Mach-O header. Spotlight indexes no bare binary, so a tool's first bytes are read here. A
per-app *Open using Rosetta* choice is read from Launch Services' per-user preferences, where
`_LSSetArchitecturePreferenceForApplicationURL` keeps it under `Architectures for arm64`.

  native      an arm64 slice and no x86_64 one; nothing to do
  universal   both slices, and no arm64-only build known from its recipe; nothing to do
  slimmable   both slices, and its recipe names an arm64-only build: an optional side quest about
              the bytes the x86_64 slices take, which fails nothing
  fixable     no arm64 slice, and the fix is known: an architecture input on its override, or an
              arm64 recipe in its family; fails light 3 with that fix as the command
  no_fix      no arm64 slice, and nothing here names an arm64 build; reported, fails nothing
  forced      an arm64 slice, and set to *Open using Rosetta*; fails light 3, cleared in Get Info
  unread      no architecture read: no executable, a script, or a file that would not open.
              Unknown, which is not Intel, so it fails nothing and is named in the details

An arm64 value for an architecture input is known in two ways (decision *An architecture input's
arm64 value is read from its recipe, or from three naming conventions*): the recipe chain names it
- GitHub Desktop's `Valid BUILD arguments are: ... "darwin-arm64"` - or the current value contains
`amd64`, `x86_64` or `x64`, whose arm64 spelling in the same convention is `arm64`. `intel`, `mac`
and the rest have no such counterpart, so an input with one is named in the note and no fix is
offered.
"""

import json
import os
import plistlib
import re
import struct
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple, TypedDict

import app_provenance
import artifacts
import cli_tools
import dtcommon
import recipe_feeds
import recipe_index
from resolution_model import (
    TIER_ONE_COMMAND,
    TIER_PER_ITEM,
    Resolution,
    item,
    make_resolution,
    normalize_shortname,
    shell_argument,
    shell_command,
)

CATEGORY = "rosetta"
RECORDS_NAME = "rosetta.json"
RECORDS_SCHEMA = 1
KIND_APP = "app"
KIND_TOOL = "tool"
# Where Launch Services keeps per-user choices about an app, Rosetta among them; owned by the
# user and readable without privileges. Typed as str: tests/host_guard.py points it nowhere.
LAUNCH_SERVICES_PREFERENCES: str = (
    "~/Library/Preferences/com.apple.LaunchServices/com.apple.LaunchServices.plist"
)
# The key LaunchServices formats as `Architectures for %@` with the machine's architecture.
ROSETTA_PREFERENCE_KEY = "Architectures for arm64"
ARM_SLICES = ("arm64", "arm64e")
INTEL_SLICE = "x86_64"
STATE_NATIVE = "native"
STATE_UNIVERSAL = "universal"
STATE_SLIMMABLE = "slimmable"
STATE_FIXABLE = "fixable"
STATE_NO_FIX = "no_fix"
STATE_FORCED = "forced"
STATE_UNREAD = "unread"
STATES = (
    STATE_NATIVE,
    STATE_UNIVERSAL,
    STATE_SLIMMABLE,
    STATE_FIXABLE,
    STATE_NO_FIX,
    STATE_FORCED,
    STATE_UNREAD,
)
# Counted in the details and never recorded: nothing about them asks for anything.
COUNTED_ONLY = (STATE_NATIVE, STATE_UNIVERSAL)
FIX_INPUT = "input"  # an architecture input on the override, set with PlistBuddy, then a run
FIX_SIBLING = "sibling"  # an arm64 recipe in the same family: make-override, then a run
FIX_SETTING = "setting"  # Open using Rosetta, cleared in Get Info; no command exists
FIXES = (FIX_INPUT, FIX_SIBLING, FIX_SETTING, "")
SOURCE_SPOTLIGHT = "spotlight"
SOURCE_HEADER = "header"
SOURCE_RECIPE = "recipe"
SOURCE_CONVENTION = "convention"
# Mach-O magics as the first four bytes read big-endian: fat and fat64 are stored big-endian, a
# thin 64-bit header little-endian on every Mac. A Java class file also starts CAFEBABE; its next
# word is a class-file version of 45 or more, where a fat header has a slice count.
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
THIN_MAGICS = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe")
MAX_FAT_SLICES = 20
CPU_ARM64 = 0x0100000C
CPU_X86_64 = 0x01000007
CPU_SUBTYPE_ARM64E = 2
CPU_NAMES = {CPU_ARM64: "arm64", CPU_X86_64: INTEL_SLICE, 7: "i386", 12: "arm", 18: "ppc"}
# Inputs named for an architecture. Matched on the name because a recipe author calls it what
# they like: 113 local recipes say `ARCH`, others `BITS`, `DOWNLOAD_ARCH`, `BUILD`, `PLATFORM`.
ARCHITECTURE_INPUT = re.compile(r"ARCH|BITS|PLATFORM|^BUILD$|^DOWNLOAD_TYPE$", re.IGNORECASE)
# The three Intel spellings whose arm64 counterpart in the same convention is `arm64`: Go and
# Debian say amd64/arm64, Apple and LLVM x86_64/arm64, Node, Electron and .NET x64/arm64.
INTEL_TOKEN = re.compile(r"(?<![A-Za-z0-9])(amd64|x86_64|x64)(?![A-Za-z0-9])", re.IGNORECASE)
UNIVERSAL_TOKEN = re.compile(r"(?<![A-Za-z0-9])universal(?![A-Za-z0-9])", re.IGNORECASE)
# A value-shaped word naming arm64 anywhere in a recipe chain: `darwin-arm64`, `aarch64`.
ARM_VALUE = re.compile(r"[A-Za-z0-9_.-]*(?<![A-Za-z0-9])(?:arm64|aarch64)(?![A-Za-z0-9])[\w.-]*")
ARM_SPELLINGS = ("arm64", "aarch64")
INSTALL_SUFFIX = ".install"
HEADER_BYTES = 8 + MAX_FAT_SLICES * 32


class ArchitectureRecord(TypedDict):
    """One app or tool not plainly native, as rosetta.json records it."""

    kind: str
    name: str
    # The bundle for an app, the file the shell finds for a tool: what the row reveals.
    path: str
    # The file whose header was read: an app's bundle (the helper finds its executable), a
    # tool's resolved real path.
    executable: str
    bundle_id: str
    architectures: List[str]
    # SOURCE_SPOTLIGHT or SOURCE_HEADER, "" when nothing was read.
    architecture_source: str
    state: str
    fix: str
    # For FIX_INPUT: the input, its value now, the arm64 value, and where that value came from.
    input_name: str
    input_value: str
    arm64_value: str
    value_source: str
    # Set when the override's Input already has the input: PlistBuddy Set, else Add.
    input_in_override: bool
    override_path: str
    # What `autopkg run` names: the override's identifier, or the sibling recipe for FIX_SIBLING.
    target: str
    sibling: str
    # For STATE_SLIMMABLE: the x86_64 slices' bytes across the bundle or the file.
    x86_64_bytes: int
    note: str
    # The fix this would name, withheld because it runs a recipe and autopkg is missing.
    withheld_fix: str


def read_slices(path: str) -> Tuple[Dict[str, int], str]:
    """({architecture: bytes}, "") from a Mach-O header, or ({}, why nothing was read).

    A thin file's one slice is the whole file. Nothing is executed or mapped.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(HEADER_BYTES)
        size = os.path.getsize(path)
    except OSError as read_error:
        return {}, "did not read ({})".format(type(read_error).__name__)
    if len(head) < 8:
        return {}, "not a Mach-O file"
    if head[:4] in THIN_MAGICS:
        cpu, subtype = struct.unpack("<II", head[4:12])
        return {slice_name(cpu, subtype): size}, ""
    magic, count = struct.unpack(">II", head[:8])
    if magic not in (FAT_MAGIC, FAT_MAGIC_64) or not 0 < count <= MAX_FAT_SLICES:
        if head[:2] == b"#!":
            return {}, "a script, which runs as whatever architecture its interpreter has"
        return {}, "not a Mach-O file"
    # fat_arch is five 32-bit words, fat_arch_64 two words, two 64-bit offsets and two words.
    layout, width = (">IIQQII", 32) if magic == FAT_MAGIC_64 else (">IIIII", 20)
    slices: Dict[str, int] = {}
    for position in range(count):
        start = 8 + position * width
        if len(head) < start + width:
            return {}, "a fat header longer than the file"
        fields = struct.unpack(layout, head[start : start + width])
        name = slice_name(fields[0], fields[1])
        slices[name] = slices.get(name, 0) + int(fields[3])
    return slices, ""


def slice_name(cpu: int, subtype: int) -> str:
    if cpu == CPU_ARM64 and subtype & 0xFF == CPU_SUBTYPE_ARM64E:
        return "arm64e"
    return CPU_NAMES.get(cpu, "cpu-{}".format(cpu))


def read_tools(tools: Sequence[cli_tools.CliTool]) -> Dict[str, Tuple[Dict[str, int], str]]:
    """Each tool's slices by its path, and its `architectures` set on the record, sorted."""
    read: Dict[str, Tuple[Dict[str, int], str]] = {}
    for tool in tools:
        path = str(tool.get("path", "") or "")
        if not path:
            continue
        slices, note = read_slices(os.path.realpath(path))
        read[path] = (slices, note)
        tool["architectures"] = sorted(slices)
    return read


def rosetta_forced(preferences_path: str) -> Tuple[Set[str], str]:
    """(bundle ids set to Open using Rosetta, why the preference was not read, "" if it was).

    An absent file or key means nothing is set: Launch Services writes both only when a choice is
    made. Each entry is matched on an `x86_64` anywhere in its value, which contains a bookmark to
    the app beside the architecture chosen.
    """
    expanded = os.path.expanduser(preferences_path)
    try:
        with open(expanded, "rb") as handle:
            document = plistlib.load(handle)
    except FileNotFoundError:
        return set(), ""
    except dtcommon.PLIST_READ_ERRORS as read_error:
        return set(), "{} did not read ({})".format(expanded, type(read_error).__name__)
    if not isinstance(document, dict):
        return set(), "{} is not a dictionary".format(expanded)
    chosen = document.get(ROSETTA_PREFERENCE_KEY)
    if chosen is None:
        return set(), ""
    if not isinstance(chosen, dict):
        return set(), "{} in {} is not a dictionary".format(ROSETTA_PREFERENCE_KEY, expanded)
    return {str(bundle_id) for bundle_id, value in chosen.items() if names_intel(value)}, ""


def names_intel(value: Any) -> bool:
    if isinstance(value, str):
        return value == INTEL_SLICE
    if isinstance(value, (list, tuple)):
        return any(names_intel(member) for member in value)
    return False


def x86_64_bytes(bundle: str) -> int:
    """The x86_64 slices of every fat Mach-O file in a bundle, which an arm64-only build drops.

    Read only for a slimmable bundle: the main executable of an Electron app is a few tens of
    kilobytes and its frameworks hundreds of megabytes, so the executable alone misstates it.
    """
    total = 0
    for directory, _, names in os.walk(bundle):
        for name in names:
            path = os.path.join(directory, name)
            if os.path.islink(path):
                continue
            slices, _ = read_slices(path)
            if len(slices) > 1:
                total += slices.get(INTEL_SLICE, 0)
    return total


def new_record(
    kind: str, name: str, path: str, executable: str, bundle_id: str
) -> ArchitectureRecord:  # noqa: E501
    return {
        "kind": kind,
        "name": name,
        "path": path,
        "executable": executable,
        "bundle_id": bundle_id,
        "architectures": [],
        "architecture_source": "",
        "state": STATE_UNREAD,
        "fix": "",
        "input_name": "",
        "input_value": "",
        "arm64_value": "",
        "value_source": "",
        "input_in_override": False,
        "override_path": "",
        "target": "",
        "sibling": "",
        "x86_64_bytes": 0,
        "note": "",
        "withheld_fix": "",
    }


def shape(architectures: Sequence[str]) -> str:
    """STATE_NATIVE, STATE_UNIVERSAL, STATE_NO_FIX for no arm64 slice, or STATE_UNREAD."""
    if not architectures:
        return STATE_UNREAD
    native = any(name in ARM_SLICES for name in architectures)
    if native:
        return STATE_UNIVERSAL if INTEL_SLICE in architectures else STATE_NATIVE
    return STATE_NO_FIX


def survey(
    entries: Sequence[Mapping[str, Any]],
    spotlight: Mapping[str, List[str]],
    provenance: app_provenance.ProvenanceIndex,
    tools: Sequence[Mapping[str, Any]],
    tool_slices: Mapping[str, Tuple[Dict[str, int], str]],
    override_stems: Mapping[str, Tuple[str, str]],
    lookup: Mapping[str, Mapping[str, List[recipe_index.RecipeOption]]],
    index: Dict[str, Any],
    repo_root: str,
    preferences_path: str = LAUNCH_SERVICES_PREFERENCES,
    autopkg_usable: bool = True,
) -> Tuple[List[ArchitectureRecord], Dict[str, int], str]:
    """(every app and tool not plainly native, a count per state, why the Rosetta preference
    did not read or "").

    `autopkg_usable` False keeps every fix this would name and withholds the ones that run a
    recipe: such a record is `no_fix` with `withheld_fix` set, because its remedy cannot run here,
    and it blocks nothing. The Get Info setting needs no autopkg and is never withheld.
    """
    forced, preference_error = rosetta_forced(preferences_path)
    records: List[ArchitectureRecord] = []
    # A dict comprehension: a zero count for every state, so the details name each one.
    counts = {state: 0 for state in STATES}
    for entry in entries:
        path = str(entry.get("path", "") or "")
        if not path or entry.get("state") == "no_executable":
            continue
        record = new_record(
            KIND_APP, str(entry.get("app", "")), path, path, str(entry.get("bundle_id", ""))
        )  # noqa: E501
        # Spotlight first, the header behind it: a bundle Spotlight has no value for is unknown
        # to it, not Intel, so only the header's own answer can settle it.
        architectures = spotlight.get(path)
        source = SOURCE_SPOTLIGHT
        if not architectures:
            architectures, source = provenance.get("architectures", {}).get(path), SOURCE_HEADER
        if architectures is None:
            record["note"] = provenance_gap(provenance, path)
        else:
            record["architectures"] = sorted(architectures)
            record["architecture_source"] = source
        record["state"] = shape(record["architectures"])
        if record["state"] == STATE_UNIVERSAL and record["bundle_id"] in forced:
            if path in provenance.get("requires_native", set()):
                record["note"] = (
                    "set to Open using Rosetta, which LSRequiresNativeExecution ignores"  # noqa: E501
                )
            else:
                record["state"], record["fix"] = STATE_FORCED, FIX_SETTING
        if record["state"] in (STATE_NO_FIX, STATE_UNIVERSAL):
            app_fix(record, entry, override_stems, lookup, index, repo_root)
        if not autopkg_usable:
            withhold_recipe_fix(record)
        if record["state"] == STATE_SLIMMABLE:
            record["x86_64_bytes"] = x86_64_bytes(path)
        counts[record["state"]] += 1
        if record["state"] not in COUNTED_ONLY:
            records.append(record)
    for tool in tools:
        path = str(tool.get("path", "") or "")
        if not path:
            continue
        slices, unread = tool_slices.get(path, ({}, "not read this run"))
        record = new_record(KIND_TOOL, str(tool.get("name", "")), path, os.path.realpath(path), "")  # noqa: E501
        record["architectures"] = sorted(slices)
        record["architecture_source"] = SOURCE_HEADER if slices else ""
        record["note"] = unread
        record["state"] = shape(record["architectures"])
        if record["state"] in (STATE_NO_FIX, STATE_UNIVERSAL):
            tool_fix(record, tool, override_stems, lookup, index, repo_root)
        if not autopkg_usable:
            withhold_recipe_fix(record)
        if record["state"] == STATE_SLIMMABLE:
            record["x86_64_bytes"] = slices.get(INTEL_SLICE, 0)
        counts[record["state"]] += 1
        if record["state"] not in COUNTED_ONLY:
            records.append(record)
    return records, counts, preference_error


def withhold_recipe_fix(record: ArchitectureRecord) -> None:
    """A fix that runs a recipe, with autopkg missing: kept for the count, never handed over."""
    if record["state"] != STATE_FIXABLE or record["fix"] not in (FIX_INPUT, FIX_SIBLING):
        return
    record["withheld_fix"] = record["fix"]
    record["state"], record["fix"] = STATE_NO_FIX, ""
    record["note"] = "an arm64 build exists through an AutoPkg recipe; autopkg is missing here"


def provenance_gap(provenance: app_provenance.ProvenanceIndex, path: str) -> str:
    if not provenance.get("available"):
        return "the provenance helper did not run ({})".format(provenance.get("reason") or "?")
    if path in provenance.get("unreadable_paths", set()):
        return "the provenance helper could not read the bundle"
    return "the provenance helper read no executable architectures for it"


def app_fix(
    record: ArchitectureRecord,
    entry: Mapping[str, Any],
    override_stems: Mapping[str, Tuple[str, str]],
    lookup: Mapping[str, Mapping[str, List[recipe_index.RecipeOption]]],
    index: Dict[str, Any],
    repo_root: str,
) -> None:
    """What closes an app with no arm64 slice, or names an arm64-only build for a universal one.

    Only an app autopkg installs here has a fix this can name: one munki, the App Store or its
    own team delivers is theirs to rebuild, and the note says whose.
    """
    state = str(entry.get("state", ""))
    override_path = str(entry.get("override_path", "") or "")
    recipe = str(entry.get("recipe", "") or "")
    if state == "ready" and override_path:
        target = str(entry.get("override_identifier", "") or "") or stem_of(override_path)
        if input_fix(record, override_path, target, index, repo_root):
            return
    if (
        record["state"] == STATE_NO_FIX
        and recipe
        and sibling_fix(record, recipe, override_stems, lookup)
    ):  # noqa: E501
        return
    if record["state"] == STATE_NO_FIX and not record["note"]:
        record["note"] = owner_note(state, recipe, override_path)


def tool_fix(
    record: ArchitectureRecord,
    tool: Mapping[str, Any],
    override_stems: Mapping[str, Tuple[str, str]],
    lookup: Mapping[str, Mapping[str, List[recipe_index.RecipeOption]]],
    index: Dict[str, Any],
    repo_root: str,
) -> None:
    """The same for a tool, whose override is found by its `.install` recipe's name."""
    install = str(tool.get("install_recipe", "") or "")
    owner = str(tool.get("owner", "") or "")
    if owner:
        if record["state"] == STATE_NO_FIX:
            record["note"] = owner_note(owner, "", "")
        return
    found = override_stems.get(normalize_shortname(install + INSTALL_SUFFIX)) if install else None
    if found is not None:
        override_path, override_stem = found
        stem = override_stem or stem_of(override_path)
        if input_fix(record, override_path, stem, index, repo_root):
            return
    if (
        record["state"] == STATE_NO_FIX
        and install
        and sibling_fix(record, install, override_stems, lookup)
    ):  # noqa: E501
        return
    if record["state"] == STATE_NO_FIX:
        record["note"] = (
            "its override {} names no architecture input with a known arm64 value".format(
                os.path.basename(found[0])
            )
            if found
            else "no `.install` recipe here installs it"
        )


def stem_of(override_path: str) -> str:
    name = os.path.basename(override_path)
    for suffix in (".recipe.plist", ".recipe.yaml", ".recipe"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def owner_note(state: str, recipe: str, override_path: str) -> str:
    owners = {
        "munki_managed": "munki delivers it, so its build is the IT catalog's",
        "mac_app_store": "the App Store delivers it",
        "apple_bundled": "macOS ships it",
        "in_house": "built in-house, with no upstream recipe",
        "toolbox_managed": "JetBrains Toolbox delivers it",
        "updates_itself": "Downtimer's own updater delivers it",
        "updates_off": "Downtimer's own updater is turned off",
    }
    if state in owners:
        return owners[state]
    if state and not recipe and not override_path:
        # A tool's owner that is a version manager, nvm or tfenv: its build is that manager's.
        return "{} delivers it, so its build is that manager's".format(state)
    if override_path:
        return "its override {} names no architecture input with a known arm64 value".format(
            os.path.basename(override_path)
        )
    if recipe:
        return "its recipe {} has no override yet, and no arm64 recipe in its family".format(recipe)  # noqa: E501
    return "no recipe here installs it, so no arm64 build is known"


def input_fix(
    record: ArchitectureRecord,
    override_path: str,
    target: str,
    index: Dict[str, Any],
    repo_root: str,  # noqa: E501
) -> bool:
    """Fill FIX_INPUT, or STATE_SLIMMABLE for a universal one, from the override's chain."""
    found = architecture_input(override_path, index, repo_root, record["state"] == STATE_UNIVERSAL)  # noqa: E501
    if found is None:
        return False
    name, current, arm64, source, in_override = found
    record["input_name"], record["input_value"] = name, current
    record["arm64_value"], record["value_source"] = arm64, source
    record["input_in_override"] = in_override
    record["override_path"], record["target"] = override_path, target
    if record["state"] == STATE_UNIVERSAL:
        record["state"] = STATE_SLIMMABLE
    else:
        record["state"], record["fix"] = STATE_FIXABLE, FIX_INPUT
    return True


def architecture_input(
    override_path: str, index: Dict[str, Any], repo_root: str, universal: bool
) -> Optional[Tuple[str, str, str, str, bool]]:
    """(input, its value, the arm64 value, SOURCE_, whether the override sets it) or None.

    The chain is the one `autopkg run` assembles, as `recipe_feeds.recipe_feed_input` walks it.
    Only an input a step reads counts: one nothing substitutes would take a value and change
    nothing. For a universal build only a value the recipe names is offered - an arm64-only
    download is optional, and a guessed one is not worth a run.
    """
    override, _ = recipe_index.read_recipe(override_path)
    if override is None:
        return None
    override_input = recipe_index.mapping(override.get("Input"))
    start = str(override.get("ParentRecipe") or override.get("Recipe") or "")
    chain, _ = recipe_index.recipe_chain(start, index, repo_root)
    if not chain:
        return None
    inputs: Dict[str, Any] = {}
    for recipe in reversed(chain):
        inputs.update(recipe_index.mapping(recipe.get("Input")))
    inputs.update(override_input)
    # Serialized so an argument nested at any depth is found; default=str for plist data values.
    steps = json.dumps([recipe.get("Process") or [] for recipe in chain], default=str)
    # A set comprehension; a word ending a sentence keeps its full stop, which is not the value.
    named = {word.rstrip("._-") for word in ARM_VALUE.findall(json.dumps(chain, default=str))}
    candidates = sorted(
        (
            (str(name), str(value))
            for name, value in inputs.items()
            if isinstance(value, str)
            and ARCHITECTURE_INPUT.search(str(name))
            and "%{}%".format(name) in steps
        ),
        # Intel-spelled values first: git-lfs reads `ARCHITECTURE` darwin and `BITS` amd64.
        key=lambda pair: (not INTEL_TOKEN.search(pair[1]), pair[0]),
    )
    for name, current in candidates:
        arm64, source = arm64_value(current, named, universal)
        if arm64:
            return name, current, arm64, source, name in override_input
    return None


def arm64_value(current: str, named: Set[str], universal: bool) -> Tuple[str, str]:
    """(the arm64 value for an input with `current`, SOURCE_) or ("", "") when none is known."""
    if universal:
        if not UNIVERSAL_TOKEN.search(current):
            return "", ""
        for spelling in ARM_SPELLINGS:
            candidate = UNIVERSAL_TOKEN.sub(spelling, current)
            if candidate in named:
                return candidate, SOURCE_RECIPE
        return "", ""
    if INTEL_TOKEN.search(current):
        for spelling in ARM_SPELLINGS:
            candidate = INTEL_TOKEN.sub(spelling, current)
            if candidate in named:
                return candidate, SOURCE_RECIPE
        return INTEL_TOKEN.sub("arm64", current), SOURCE_CONVENTION
    # A value with no Intel spelling, like GitHub Desktop's `darwin`: only the recipe naming
    # exactly one arm64 value that extends it says what to set.
    extending = sorted(
        value for value in named if current and re.match(re.escape(current) + r"[-_.]", value)
    )
    if len(extending) == 1:
        return extending[0], SOURCE_RECIPE
    return "", ""


def sibling_fix(
    record: ArchitectureRecord,
    recipe: str,
    override_stems: Mapping[str, Tuple[str, str]],
    lookup: Mapping[str, Mapping[str, List[recipe_index.RecipeOption]]],
) -> bool:
    """An Intel-qualified recipe whose family publishes an arm64 one: `FFmpeg-amd64` to `-arm64`.

    Architecture is read as a suffix, as decision *A recipe family is a chain, not a string*
    reads it, so `IntelliJIDEA` is not an Intel build.
    """
    base = recipe[: -len(INSTALL_SUFFIX)] if recipe.endswith(INSTALL_SUFFIX) else recipe
    if not recipe_index.wrong_architecture(base, "arm64"):
        return False
    key = recipe_index.without_architecture(recipe_index.normalize(base))
    for option in lookup.get(key, {}).get("install", []):
        shortname = str(option.get("shortname", ""))
        if shortname == base or recipe_index.wrong_architecture(shortname, "arm64"):
            continue
        if recipe_index.without_architecture(recipe_index.normalize(shortname)) != key:
            continue
        found = override_stems.get(normalize_shortname(shortname + INSTALL_SUFFIX))
        record["state"], record["fix"] = STATE_FIXABLE, FIX_SIBLING
        record["sibling"] = shortname + INSTALL_SUFFIX
        record["target"] = (found[1] or stem_of(found[0])) if found else ""
        record["override_path"] = found[0] if found else ""
        return True
    return False


def fix_command(record: Mapping[str, Any]) -> str:
    """The command that closes a fixable record, or "" where none can be handed over safely."""
    if record.get("fix") == FIX_INPUT:
        value = str(record.get("arm64_value", ""))
        target = str(record.get("target", ""))
        override = str(record.get("override_path", ""))
        if not (target and override and recipe_feeds.PLISTBUDDY_SAFE.match(value)):
            return ""
        return shell_command(
            "/usr/libexec/PlistBuddy -c",
            shell_argument(
                "{} :Input:{} {}{}".format(
                    "Set" if record.get("input_in_override") else "Add",
                    record.get("input_name"),
                    "" if record.get("input_in_override") else "string ",
                    value,
                )
            ),
            shell_argument(override),
            "&& autopkg run -v",
            shell_argument(target),
        )
    if record.get("fix") == FIX_SIBLING:
        target = str(record.get("target", ""))
        if target:
            return shell_command("autopkg run -v", shell_argument(target))
        sibling = str(record.get("sibling", ""))
        return shell_command(
            "autopkg make-override",
            shell_argument(sibling),
            "&& autopkg run -v",
            shell_argument(sibling),
        )
    return ""


def publish(
    support_dir: str, records: List[ArchitectureRecord], counts: Dict[str, int], forced_note: str
) -> None:
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        {"installs": records, "counts": counts, "rosetta_preference_note": forced_note},
        "architecture records not published",
    )


def blocking(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """No arm64 slice with a known fix, or set to Open using Rosetta: these fail light 3."""
    return [record for record in records if record.get("state") in (STATE_FIXABLE, STATE_FORCED)]


def describe(
    records: Sequence[ArchitectureRecord], counts: Mapping[str, int], forced_note: str
) -> List[str]:
    """One count line, then each recorded install and its state."""
    lines = [
        "  architectures: {} native, {} universal, {} with an arm64-only build offered, {} "
        "needing Rosetta with a known fix, {} needing Rosetta with none known, {} set to Open "
        "using Rosetta, {} not read{}".format(
            counts.get(STATE_NATIVE, 0),
            counts.get(STATE_UNIVERSAL, 0),
            counts.get(STATE_SLIMMABLE, 0),
            counts.get(STATE_FIXABLE, 0),
            counts.get(STATE_NO_FIX, 0),
            counts.get(STATE_FORCED, 0),
            counts.get(STATE_UNREAD, 0),
            "; the Rosetta preference was not read: " + forced_note if forced_note else "",
        )
    ]
    lines.extend(
        "    {} {}: {}".format(record["kind"], record["name"], describe_record(record))
        for record in records
        if record["state"] != STATE_UNREAD
    )
    # One line per reason for the unread ones: two dozen scripts are one fact, not two dozen.
    reasons: Dict[str, List[str]] = {}
    for record in records:
        if record["state"] == STATE_UNREAD:
            reasons.setdefault(record["note"] or "no reason recorded", []).append(record["name"])
    lines.extend(
        "    not read, {}: {}".format(reason, ", ".join(sorted(names)))
        for reason, names in sorted(reasons.items())
    )
    return lines


def describe_record(record: Mapping[str, Any]) -> str:
    state = record.get("state")
    slices = "/".join(record.get("architectures") or []) or "no architecture read"
    if state == STATE_FIXABLE and record.get("fix") == FIX_INPUT:
        return "{}; {} is {}, and {} fetches the arm64 build ({})".format(
            slices,
            record.get("input_name"),
            record.get("input_value") or '""',
            record.get("arm64_value"),
            "a value its recipe names"
            if record.get("value_source") == SOURCE_RECIPE
            else "the arm64 spelling of the same convention; its recipe names no arm64 value",
        )
    if state == STATE_FIXABLE:
        return "{}; its family publishes {}".format(slices, record.get("sibling"))
    if state == STATE_FORCED:
        return "{}, and set to Open using Rosetta".format(slices)
    if state == STATE_SLIMMABLE:
        return "{}; its recipe offers {} {}, an arm64-only build ({} in x86_64 slices)".format(
            slices, record.get("input_name"), record.get("arm64_value"), size(record)
        )
    return "{}{}".format(slices, "; " + str(record.get("note")) if record.get("note") else "")


def size(record: Mapping[str, Any]) -> str:
    megabytes = int(record.get("x86_64_bytes") or 0) / 1_000_000
    return "{:.1f} MB".format(megabytes)


def records_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(status_path), RECORDS_NAME)


def resolve(status_path: str, records: Optional[List[Dict[str, Any]]] = None) -> List[Resolution]:
    """Fixable and forced installs, which block; no-fix ones and the side quest, which do not.

    `records` is a re-check's fresh reading; absent, the light's artifact is read.
    """
    if records is None:
        records = artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "installs")
    records = sorted(records, key=lambda record: str(record.get("name", "")))
    artifacts.unhandled(
        "architecture state", [str(record.get("state", "")) for record in records], STATES
    )
    artifacts.unhandled(
        "architecture fix", [str(record.get("fix", "")) for record in records], FIXES
    )  # noqa: E501
    found: List[Resolution] = []
    fixable = [record for record in records if record.get("state") == STATE_FIXABLE]
    if fixable:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_ONE_COMMAND,
                blocks_light=True,
                key="rosetta.arm64-available",
                detail=(
                    "Each has no arm64 slice, so on this Mac it runs translated by Rosetta: "
                    "slower, and on a translation layer Apple may not keep. Its recipe can fetch "
                    "an arm64 build instead, either by an architecture input on the override set "
                    "to the Intel value, or by an arm64 recipe in the same family."
                ),
                count=len(fixable),
                items=[
                    item(
                        "{} {}".format(record.get("name"), describe_record(record)),
                        str(record.get("path", "")),
                        fix_command(record),
                    )
                    for record in fixable
                ],
                command="",
                command_note=(
                    "An input fix sets the override's input with PlistBuddy - Set where the "
                    "override already has it, Add where the value comes from a parent - then "
                    "runs the override, which installs the arm64 build. A value from the naming "
                    "convention rather than the recipe is the vendor's arm64 spelling for the same "
                    "scheme; if the run finds no download for it, set the input back. A family fix "
                    "makes an override of the arm64 recipe and runs it. Re-check This reads the "
                    "executable's header again."
                ),
            )
        )
    forced = [record for record in records if record.get("state") == STATE_FORCED]
    if forced:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=True,
                key="rosetta.forced",
                detail=(
                    "Each is universal, with an arm64 slice, and its Get Info window has *Open "
                    "using Rosetta* ticked, so macOS runs its Intel slice translated."
                ),
                count=len(forced),
                items=[
                    item(
                        "{} {}".format(record.get("name"), describe_record(record)),
                        str(record.get("path", "")),
                    )
                    for record in forced
                ],
                command="",
                command_note=(
                    "No command clears it: Launch Services sets it only through Get Info. Reveal "
                    "the app, press Command-I, untick Open using Rosetta, and quit and reopen the "
                    "app. Re-check This reads the preference again."
                ),
                walkthrough="clear-open-using-rosetta",
            )
        )
    no_fix = [record for record in records if record.get("state") == STATE_NO_FIX]
    if no_fix:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                actionable=False,
                key="rosetta.no-arm64-known",
                detail=(
                    "Each has no arm64 slice, and nothing here names an arm64 build: no "
                    "architecture input with a known arm64 value, no arm64 recipe in its family, "
                    "or another manager delivers it. Nothing closes it from here, so nothing fails "
                    "for it."
                ),
                count=len(no_fix),
                items=[
                    item(
                        "{} {}".format(record.get("name"), describe_record(record)),
                        str(record.get("path", "")),
                    )
                    for record in no_fix
                ],
                command="",
                command_note=(
                    "Nothing to run. If the vendor publishes an arm64 or universal build, the "
                    "recipe that installs it needs an input or a variant for it."
                ),
            )
        )
    slimmable = [record for record in records if record.get("state") == STATE_SLIMMABLE]
    if slimmable:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_ONE_COMMAND,
                blocks_light=False,
                key="rosetta.arm64-only-offered",
                detail=(
                    "Each is universal and runs natively, and has x86_64 slices this Mac never "
                    "runs. Its recipe names an arm64-only download. Nothing is wrong, so nothing "
                    "fails for it: switching saves disk and download size, {} here.".format(
                        size(
                            {
                                "x86_64_bytes": sum(
                                    int(r.get("x86_64_bytes") or 0) for r in slimmable
                                )
                            }
                        )  # noqa: E501
                    )
                ),
                count=len(slimmable),
                items=[
                    item(
                        "{} {}".format(record.get("name"), describe_record(record)),
                        str(record.get("path", "")),
                        fix_command(dict(record, fix=FIX_INPUT)),
                    )
                    for record in slimmable
                ],
                command="",
                command_note=(
                    "Each command sets the override's input to the arm64-only value its recipe "
                    "names and runs it. Optional: the universal build works."
                ),
                walkthrough="arm64-only-build",
            )
        )
    return found


def examined(status_path: str) -> bool:
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    return not error and isinstance(document.get("installs"), list)


# Covariant in its values, so a reader answering only lists, never None, is one too.
AppReader = Callable[[List[str]], Mapping[str, Optional[List[str]]]]


def helper_architectures(config: Dict[str, Any]) -> AppReader:
    """The provenance helper, asked for nothing but the architectures of the bundles given."""

    def read(paths: List[str]) -> Mapping[str, Optional[List[str]]]:
        index = app_provenance.load_provenance(config, paths)
        # A dict comprehension: each bundle to its architectures, None where none were read.
        return {path: index["architectures"].get(path) for path in paths}

    return read


def refreshed(
    records: List[Dict[str, Any]], app_reader: AppReader, preferences_path: str
) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """(each record read again from disk, blocking paths that could not be measured).

    An install that is gone, or now has an arm64 slice and no Rosetta setting, drops its record.
    One whose architectures or Rosetta preference will not read keeps its recorded state.
    """
    listed = [record for record in records if isinstance(record, dict)]
    apps = [
        str(record.get("executable", "")) for record in listed if record.get("kind") == KIND_APP
    ]  # noqa: E501
    app_architectures = app_reader(apps) if apps else {}
    forced, preference_error = rosetta_forced(preferences_path)
    fresh_records: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    for record in listed:
        path = str(record.get("path", ""))
        if not path or not os.path.lexists(path):
            continue
        if record.get("kind") == KIND_APP:
            architectures = app_architectures.get(str(record.get("executable", "")))
            unread = "" if architectures is not None else "its architectures did not read"
        else:
            slices, unread = read_slices(str(record.get("executable", "")))
            architectures = sorted(slices)
        if not architectures:
            if record.get("state") in (STATE_FIXABLE, STATE_FORCED):
                unmeasured[path] = unread or "no architecture read"
            fresh_records.append(record)
            continue
        now = shape(architectures)
        was = record.get("state")
        if now == STATE_NATIVE:
            continue
        if now == STATE_UNIVERSAL and was == STATE_FORCED:
            if preference_error:
                unmeasured[path] = preference_error
                fresh_records.append(record)
            elif record.get("bundle_id") in forced:
                fresh_records.append(dict(record, architectures=architectures))
            continue
        if now == STATE_UNIVERSAL and was in (STATE_FIXABLE, STATE_NO_FIX, STATE_UNREAD):
            # An arm64 slice now; a universal build is not asked about again until the light runs.
            continue
        fresh_records.append(dict(record, architectures=architectures))
    return fresh_records, unmeasured


def rechecked(
    status_path: str, config: Dict[str, Any], app_reader: Optional[AppReader] = None
) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from a fresh read of each install, blocking paths kept unread, why nothing was).

    Offline and authoritative: the executable's header and the Launch Services preference are on
    this disk. The artifact is what names the installs, so one that will not load verifies nothing.
    """
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return [], {}, error
    listed = document.get("installs")
    if not isinstance(listed, list):
        return [], {}, "{} has no `installs` list".format(RECORDS_NAME)
    reader = app_reader or helper_architectures(config)
    records, unmeasured = refreshed(listed, reader, LAUNCH_SERVICES_PREFERENCES)
    return resolve(status_path, records), unmeasured, ""
