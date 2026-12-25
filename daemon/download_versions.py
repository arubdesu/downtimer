#!/usr/bin/env managed_python3
"""What version a `--check` run's download is, read from the file's own metadata.

A `.download` recipe that fetches a stable URL with no version-providing step before
EndOfCheckPhase prints no version, but the run still leaves the artifact in downtimer's private
cache and names it in the receipt it writes. The artifact states its own version in metadata
written for machines, so nothing here executes, mounts or installs anything from it:

- a zip: the bundled app's Info.plist, read through `zipfile` without extracting;
- a flat package: its `Distribution`, else a component's `PackageInfo`, the two XML files
  `/usr/bin/xar` extracts by name into a temporary directory, payload untouched.

A disk image is not read here: that needs a mount. What answers for one is the operator's own
full run of the same override, matched to this download by the ETag and length the server sent:
its Versioner mounted the image and output the bundle's version. `mounted_dmg` mounts it only
when `AutopkgMountDiskImagesForVersions` is on. Nor is a version read from a
file name or URL, which is a naming convention rather than a statement by the release (decision
*An app update is measured against the installed copy, and an unread one blocks only on the run
that downloads it*).
Each reader answers with why it could not, because unknown is not zero. A file `cache_prune` left
as a stand-in, its download's size with no data in it, is never read: its zeros are not the
download (`stand_in_reason`).
"""

import errno
import glob
import os
import plistlib
import re
import shutil
import stat
import tempfile
import urllib.parse
import xml.etree.ElementTree as ElementTree
import zipfile
import zlib
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import binary_version
import child_usage
import dtcommon

# The processor that ends a `--check`; a `version` output after it was never reached by one.
END_OF_CHECK_PHASE = "EndOfCheckPhase"
SOURCE_DISTRIBUTION = "download-distribution"
SOURCE_PACKAGEINFO = "download-packageinfo"
SOURCE_BUNDLE = "download-bundle"
# A bundle's Info.plist at the top of a zip or one folder down, which is where a vendor's
# `.app.zip` puts it. Deeper is a bundle inside another bundle, not the one installed.
ZIPPED_INFO_PLIST = re.compile(r"^(?:[^/]+/)?[^/]+\.app/Contents/Info\.plist$")
XAR = "/usr/bin/xar"
# A flat package is a xar archive; its first four bytes say so whatever the file is named.
XAR_MAGIC = b"xar!"
# Two small XML files, and a timeout for a tool that measured 0.01s per package on this Mac.
XAR_TIMEOUT = 30
# Larger than any Distribution or PackageInfo seen here (the AWS CLI's is 1.6 KB) by three
# orders of magnitude, so a hostile archive cannot have this module parse a gigabyte of XML.
METADATA_READ_LIMIT = 4 * 1024 * 1024
# A file stored compressed in its xattrs, or one whose data is in the cloud, allocates no blocks
# and is not empty: neither is a stand-in, and opening the second would fetch it.
NOT_STAND_IN_FLAGS = stat.UF_COMPRESSED | getattr(stat, "SF_DATALESS", 0x40000000)

Runner = Callable[[List[str], int], Tuple[int, str, str]]
# (version, build, source, why neither was read): what every reader below answers.
DownloadVersion = Tuple[str, str, str, str]


def check_receipt(cache_dir: str, recipe: str, started: float) -> str:
    """The newest receipt `autopkg run --check <recipe>.download` wrote since `started`, or "".

    autopkg names a receipt for the recipe argument minus its last extension, so `AWSCLI.download`
    writes `AWSCLI-receipt-<local time>.plist`, under the recipe's identifier, which the command
    line does not name: every identifier's receipts are searched. Only one written since the run
    began counts, so an earlier run's download is never read as this one's.
    """
    if not cache_dir or not recipe:
        return ""
    pattern = os.path.join(
        glob.escape(cache_dir), "*", "receipts", glob.escape(recipe) + "-receipt-*.plist"
    )
    newest, newest_mtime = "", started - 1
    for path in glob.glob(pattern):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if mtime >= newest_mtime:
            newest, newest_mtime = path, mtime
    return newest


def ask_receipt(cache_dir: str, recipe: str, pinned: str, started: float) -> str:
    """The receipt a CLI tool's upstream ask wrote since `started`: by the pinned `.download`
    identifier's folder when the ask ran one (autopkg names that receipt for the identifier cut
    at its last dot, so the recipe's name finds nothing), else by the recipe's name."""
    if pinned:
        return identifier_receipt(cache_dir, pinned, started)
    return check_receipt(cache_dir, recipe, started)


def identifier_receipt(cache_dir: str, identifier: str, started: float) -> str:
    """The newest receipt a `--check` run by `identifier` wrote since `started`, or "".

    A run by identifier writes into `<cache>/<identifier>/receipts/` under a name autopkg cuts at
    the identifier's last dot, which two recipes of one family share, so the folder decides.
    """
    if not cache_dir or not identifier:
        return ""
    pattern = os.path.join(glob.escape(cache_dir), glob.escape(identifier), "receipts", "*.plist")
    newest, newest_mtime = "", started - 1
    for path in glob.glob(pattern):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if mtime >= newest_mtime:
            newest, newest_mtime = path, mtime
    return newest


def offer_in_receipt(receipt_path: str) -> Tuple[str, str, str]:
    """(the `version` a step before EndOfCheckPhase output, the download's path, why neither).

    The version is the `%version%` the recipe goes on to use. autopkg's report plist cannot answer
    either: URLDownloader's summary row has only the path.
    """
    if not receipt_path:
        return "", "", "autopkg wrote no receipt for this run"
    try:
        with open(receipt_path, "rb") as handle:
            steps = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as receipt_error:
        return "", "", "its receipt did not read ({})".format(type(receipt_error).__name__)
    if not isinstance(steps, list):
        return "", "", "its receipt is not a list of steps"
    stated, download, failure = "", "", ""
    for step in steps:
        if isinstance(step, dict) and step.get("RecipeError"):
            error = str(step["RecipeError"]).strip()
            # Classified whole: curl's line sits below a progress meter, so the first line of
            # an untrusted-chain failure is "% Total % Received" and names nothing.
            failure = untrusted_chain(error) or error.splitlines()[0]
        if not isinstance(step, dict) or "Processor" not in step:
            continue
        if str(step.get("Processor", "")).endswith(END_OF_CHECK_PHASE):
            break
        output = step.get("Output")
        if not isinstance(output, dict):
            continue
        version = str(output.get("version", "") or "")
        # A placeholder fills the slot when a provider found nothing, Sparkle's among them.
        if version and binary_version.release_shaped(version):
            stated = version
        download = str(output.get("pathname", "") or download)
    if failure and not download:
        # A run that failed before its download step left nothing of its own to read.
        return stated, "", "the check failed before downloading: " + failure
    return stated, download, ""


def download_identity(receipt_path: str) -> Tuple[str, str]:
    """(ETag, Content-Length) the server sent for the download a step before EndOfCheckPhase.

    URLDownloader outputs both whether or not it fetched anything, so a run that found its copy
    current still names which file that copy is. ("", "") for a receipt naming neither.
    """
    try:
        with open(receipt_path, "rb") as handle:
            steps = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return "", ""
    etag, size = "", ""
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or "Processor" not in step:
            continue
        if str(step.get("Processor", "")).endswith(END_OF_CHECK_PHASE):
            break
        output = step.get("Output")
        if isinstance(output, dict) and output.get("pathname"):
            etag, size = str(output.get("etag", "") or ""), str(output.get("file_size", "") or "")
    return etag, size


def version_from_operator_run(
    operator_cache: str, target: str, etag: str, size: str
) -> Tuple[str, str]:
    """(the version the operator's own run of `target` read from this same download, why not).

    A `--check` stops before any step that opens a disk image, but a full run of the same
    override in autopkg's own cache goes on to a Versioner or AppDmgVersioner, which mounts the
    image and outputs the bundle's version. That version answers for this check's download only
    when the server identified both downloads as one file: the same ETag and the same length,
    the pair autopkg's own URLDownloader compares to decide a download is unchanged. Receipts
    are read newest first and the first run with a version after the matching download decides;
    several versions in one run is unknown.
    """
    if not operator_cache or not target:
        return "", "no autopkg cache of your own was named"
    if not etag or not size:
        return "", "the server named no ETag and length for the download"
    receipts = os.path.join(operator_cache, target, "receipts")
    try:
        names = [name for name in os.listdir(receipts) if name.endswith(".plist")]
    except FileNotFoundError:
        return "", "your AutoPkg cache has no run of it"
    except OSError as list_error:
        return "", "its receipts in your AutoPkg cache did not read ({})".format(
            type(list_error).__name__
        )
    dated: List[Tuple[float, str]] = []
    for name in names:
        try:
            dated.append((os.path.getmtime(os.path.join(receipts, name)), name))
        except OSError:
            continue
    matched = False
    for _, name in sorted(dated, reverse=True):
        path = os.path.join(receipts, name)
        try:
            with open(path, "rb") as handle:
                steps = plistlib.load(handle)
        except dtcommon.PLIST_READ_ERRORS:
            continue
        stated = versions_after_download(steps, etag, size)
        # None is another file, and empty a `--check` of this one: neither decides.
        if not stated:
            matched = matched or stated is not None
            continue
        if len(stated) == 1:
            return next(iter(stated)), ""
        return "", "your run of the same download output {} versions".format(len(stated))
    if matched:
        return "", "no run of it in your AutoPkg cache read a version from the same file"
    return "", "no run of it in your AutoPkg cache downloaded the same file"


def versions_after_download(steps: Any, etag: str, size: str) -> Optional[Set[str]]:
    """The distinct versions steps output after a download matching `etag` and `size`.

    None when no step downloaded that file; an empty set when one did and nothing after it
    output a version, which a `--check` always is.
    """
    stated: Optional[Set[str]] = None
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict):
            continue
        output = step.get("Output")
        if not isinstance(output, dict):
            continue
        if output.get("pathname"):
            same = str(output.get("etag", "")) == etag and str(output.get("file_size", "")) == size
            stated = set() if same else None
            continue
        version = str(output.get("version", "") or "")
        if stated is not None and version and binary_version.release_shaped(version):
            stated.add(version)
    return stated


# curl refusing the server's chain: exit 60, whose message starts "SSL certificate problem".
# A network that inspects TLS re-signs every site with its own root, which curl does not trust,
# and that is what this looks like from here: the TailScale check failed with "self signed
# certificate in certificate chain" where `openssl s_client` showed a leaf issued by Cloudflare
# Gateway's managed CA. Neither string names the issuer, and naming it would take a connection
# of our own - see decision *A certificate curl refuses is named, not diagnosed*.
CURL_UNTRUSTED_CHAIN = re.compile(r"curl: \(60\)[^\n]*|SSL certificate problem:[^\n]*")
UNTRUSTED_CHAIN_REASON = (
    "the certificate chain is not trusted by curl (TLS inspection on this network?)"
)


def untrusted_chain(output: str) -> str:
    """The reason for a check curl failed on an untrusted certificate chain, or ""."""
    found = CURL_UNTRUSTED_CHAIN.search(output)
    if not found:
        return ""
    return "{}: {}".format(UNTRUSTED_CHAIN_REASON, found.group(0).strip())


def version_in_download(
    path: str, package_id: str = "", bundle_id: str = "", runner: Optional[Runner] = None
) -> DownloadVersion:
    """What the downloaded file says its version is, matched to the installed copy.

    `package_id` is the receipt's package id for a CLI tool, `bundle_id` the installed app's
    identifier; with neither, only an artifact with exactly one candidate answers. `runner`
    defaults to `dtcommon.run` looked up at the call, so a test scripting that answers xar too.
    """
    if not path:
        return "", "", "", "the run downloaded nothing"
    stand_in = stand_in_reason(path)
    if stand_in:
        return "", "", "", stand_in
    if zipfile.is_zipfile(path):
        short, build, why = bundle_in_zip(path, bundle_id)
        return short, build, SOURCE_BUNDLE if short or build else "", why
    try:
        with open(path, "rb") as handle:
            magic = handle.read(len(XAR_MAGIC))
    except OSError as open_error:
        return (
            "",
            "",
            "",
            "{} did not open ({})".format(os.path.basename(path), type(open_error).__name__),
        )
    if magic == XAR_MAGIC:
        return version_in_flat_package(path, package_id, bundle_id, runner or dtcommon.run)
    if path.lower().endswith(".dmg"):
        return (
            "",
            "",
            "",
            "{} is a disk image, which cannot be read without mounting it".format(
                os.path.basename(path)
            ),
        )
    return "", "", "", "{} is neither a zip nor a flat package".format(os.path.basename(path))


def stand_in_reason(path: str) -> str:
    """Why the file at `path` is not its download, when it is the prune's stand-in, else ""."""
    if is_stand_in(path):
        return "{} is a stand-in the cache prune left, not the download".format(
            os.path.basename(path)
        )
    return ""


def is_stand_in(path: str) -> bool:
    """Whether `path` is a regular file with a size and not one byte of data stored anywhere.

    Two proofs, both required: no allocated blocks, and `lseek(SEEK_DATA)` finding no data from
    offset 0 (ENXIO). A real file of zeros allocates its blocks and has data at 0; a sparse file
    with any data written has blocks. Compressed and dataless files are excluded by flag first.
    """
    try:
        status = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(status.st_mode) or status.st_size <= 0 or status.st_blocks != 0:
        return False
    if getattr(status, "st_flags", 0) & NOT_STAND_IN_FLAGS:
        return False
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        os.lseek(descriptor, 0, os.SEEK_DATA)
    except OSError as seek_error:
        return seek_error.errno == errno.ENXIO
    finally:
        os.close(descriptor)
    return False


def bundle_in_zip(path: str, bundle_id: str) -> Tuple[str, str, str]:
    """(CFBundleShortVersionString, CFBundleVersion, why neither was read) of the zipped bundle.

    The bundle is matched by the installed copy's identifier, so a zip containing a helper beside
    the app cannot answer for it; with no identifier to match, only a zip with one bundle does.
    """
    if not path or not zipfile.is_zipfile(path):
        return "", "", ""
    try:
        with zipfile.ZipFile(path) as archive:
            # A comprehension over the archive's names: the candidate bundles' Info.plists.
            contents = [
                archive.read(name) for name in archive.namelist() if ZIPPED_INFO_PLIST.match(name)
            ]
    # Encrypted members raise RuntimeError, an unsupported method NotImplementedError, and a
    # truncated stream zlib.error or EOFError; any of them is a zip this cannot read, not an error.
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, zlib.error) as zip_error:
        return "", "", "its zip did not read ({})".format(type(zip_error).__name__)
    bundles: List[Dict[str, Any]] = []
    for content in contents:
        try:
            info = plistlib.loads(content)
        except dtcommon.PLIST_READ_ERRORS:
            continue
        if isinstance(info, dict):
            bundles.append(info)
    if bundle_id:
        bundles = [info for info in bundles if info.get("CFBundleIdentifier") == bundle_id]
    if len(bundles) != 1:
        return (
            "",
            "",
            "its zip contains {} identified as {}".format(
                dtcommon.counted(len(bundles), "bundle"), bundle_id or "anything"
            ),
        )
    return (
        str(bundles[0].get("CFBundleShortVersionString", "") or ""),
        str(bundles[0].get("CFBundleVersion", "") or ""),
        "",
    )


def version_in_flat_package(
    path: str, package_id: str, bundle_id: str, runner: Runner
) -> DownloadVersion:
    """A flat package's version for the installed copy: Distribution first, PackageInfo second.

    One xar run extracts `Distribution` and a root `PackageInfo`, whichever exist (xar skips a
    named member that is absent and still exits 0). A product archive's Distribution states each
    component's version on its `pkg-ref`, and a component package's PackageInfo states its own.
    A second run, only when the Distribution leaves it open, reads the components' PackageInfo.
    """
    scratch = tempfile.mkdtemp(prefix="downtimer-pkg-")
    # Held for the stop handler, which ends the process without running the `finally` below.
    child_usage.hold_temporary(scratch)
    try:
        why = extract(path, scratch, ["Distribution", "PackageInfo"], runner)
        if why:
            return "", "", "", why
        distribution = read_xml(os.path.join(scratch, "Distribution"))
        if distribution is not None:
            return from_distribution(path, distribution, package_id, bundle_id, scratch, runner)
        info = read_xml(os.path.join(scratch, "PackageInfo"))
        if info is None:
            return (
                "",
                "",
                "",
                "{} contains no Distribution or PackageInfo that parses".format(
                    os.path.basename(path)
                ),
            )
        return from_package_infos([info], package_id, bundle_id)
    finally:
        child_usage.release_temporary(scratch)
        shutil.rmtree(scratch, ignore_errors=True)


def extract(path: str, destination: str, members: Sequence[str], runner: Runner) -> str:
    """Extract the named members into `destination`; "" on success, else why not."""
    code, _, stderr = runner([XAR, "-xf", path, "-C", destination, *members], XAR_TIMEOUT)
    if code != 0:
        reason = (stderr.strip().splitlines() or ["exit {}".format(code)])[-1]
        dtcommon.log("download versions: xar could not read {}: {}".format(path, reason))
        return "{} did not read as a package ({})".format(os.path.basename(path), reason)
    return ""


def read_xml(path: str) -> Optional[ElementTree.Element]:
    """The parsed root, or None for a file that is absent, oversized or not XML.

    ElementTree on expat resolves no external entity, and expat refuses entity expansion past
    its amplification limit, so a hostile Distribution fails to parse rather than reaching out.
    """
    try:
        with open(path, "rb") as handle:
            content = handle.read(METADATA_READ_LIMIT + 1)
    except OSError:
        return None
    if len(content) > METADATA_READ_LIMIT:
        return None
    try:
        return ElementTree.fromstring(content)
    except ElementTree.ParseError:
        return None


def from_distribution(
    path: str,
    distribution: ElementTree.Element,
    package_id: str,
    bundle_id: str,
    scratch: str,
    runner: Runner,
) -> DownloadVersion:
    """The version the Distribution states for the installed copy's package or bundle.

    A Distribution repeats a `pkg-ref` several times for one package, the version on one of them
    and the component on another, so they are merged by id first. A package is named by its
    `id` or its `packageIdentifier`: Go's ref is `org.golang.go.pkg` and installs
    `org.golang.go`. Several packages and nothing to choose between them by is unknown, never
    the first one listed: the node installer's npm is a different version from its node.
    """
    refs: Dict[str, Dict[str, str]] = {}
    bundles: List[Tuple[str, str, str]] = []
    for element in distribution.iter("pkg-ref"):
        ref_id = element.get("id", "")
        if not ref_id:
            continue
        merged = refs.setdefault(ref_id, {"version": "", "identifier": "", "component": ""})
        merged["version"] = merged["version"] or element.get("version", "")
        merged["identifier"] = merged["identifier"] or element.get("packageIdentifier", "")
        text = (element.text or "").strip()
        if text.startswith("#"):
            merged["component"] = merged["component"] or urllib.parse.unquote(text[1:])
        for bundle in element.iter("bundle"):
            bundles.append(
                (
                    bundle.get("id", ""),
                    bundle.get("CFBundleShortVersionString", ""),
                    bundle.get("CFBundleVersion", ""),
                )
            )
    name = os.path.basename(path)
    if bundle_id:
        # A set comprehension: the distinct figures stated for the installed bundle's identifier.
        stated = {(short, build) for ident, short, build in bundles if ident == bundle_id}
        if len(stated) == 1:
            short, build = next(iter(stated))
            return short, build, SOURCE_DISTRIBUTION, ""
    if package_id:
        # Refs that name the installed tool's package, by either of the ids a ref can have.
        chosen = [ref for ref_id, ref in refs.items() if package_id in (ref_id, ref["identifier"])]
    elif bundle_id:
        chosen = []
    else:
        # A list comprehension: the refs that point at something, when there is only one.
        candidates = [ref for ref in refs.values() if ref["version"] or ref["component"]]
        chosen = candidates if len(candidates) == 1 else []
    if len(chosen) == 1 and chosen[0]["version"]:
        return chosen[0]["version"], "", SOURCE_DISTRIBUTION, ""
    # Unanswered by the Distribution itself: the components' PackageInfo, matched the same way.
    components = [ref["component"] for ref in (chosen or refs.values()) if ref["component"]]
    # Only names inside the archive: a component is a relative name, never a path out of it.
    components = [
        component
        for component in components
        if not component.startswith("/") and ".." not in component.split("/")
    ]
    if not components:
        return "", "", "", no_match(name, package_id, bundle_id, len(refs))
    members = [component + "/PackageInfo" for component in components]
    why = extract(path, scratch, members, runner)
    if why:
        return "", "", "", why
    # A comprehension over the extracted members, dropping any that did not parse.
    parsed = [read_xml(os.path.join(scratch, member)) for member in members]
    infos = [info for info in parsed if info is not None]
    version, build, source, why = from_package_infos(infos, package_id, bundle_id)
    if version or build:
        return version, build, source, why
    return "", "", "", no_match(name, package_id, bundle_id, len(refs))


def from_package_infos(
    infos: List[ElementTree.Element], package_id: str, bundle_id: str
) -> DownloadVersion:
    """The version one component's PackageInfo states, matched to the installed copy."""
    if bundle_id:
        # A set comprehension: the distinct figures any component states for the bundle.
        stated = {
            (bundle.get("CFBundleShortVersionString", ""), bundle.get("CFBundleVersion", ""))
            for info in infos
            for bundle in info.iter("bundle")
            if bundle.get("id") == bundle_id and bundle.get("CFBundleShortVersionString")
        }
        if len(stated) == 1:
            short, build = next(iter(stated))
            return short, build, SOURCE_PACKAGEINFO, ""
        return "", "", "", "its package states no single version for {}".format(bundle_id)
    if package_id:
        infos = [info for info in infos if info.get("identifier") == package_id]
    # A comprehension: what each remaining component says its version is.
    versions = [str(info.get("version", "")) for info in infos if info.get("version")]
    if len(versions) == 1:
        return versions[0], "", SOURCE_PACKAGEINFO, ""
    return (
        "",
        "",
        "",
        "its package's {} no single version for {}".format(
            dtcommon.counted(len(infos), "component states", "components state"),
            package_id or "the tool",
        ),
    )


def no_match(name: str, package_id: str, bundle_id: str, ref_count: int) -> str:
    """Why a Distribution answered for none of its packages."""
    if package_id:
        packages = dtcommon.counted(ref_count, "package")
        return "none of the {} {} names is {}".format(packages, name, package_id)
    if bundle_id:
        return "{} states no version for {}".format(name, bundle_id)
    return "{} names {} packages and the installed tool's package is not known".format(
        name, ref_count
    )
