#!/usr/bin/env managed_python3
"""Write a signed item for a release archive into the update feed the experimental updater reads.

Given a zipped, notarized `Downtimer.app` and an Ed25519 private key **file**, this reads the
version, build and minimum macOS from the archive's own Info.plist, signs the archive's bytes, and
writes the feed: an RSS document in Sparkle's appcast format, so Sparkle's `generate_appcast` and
this tool write the same thing and either can be swapped for the other. The file is `index.xml`,
not Sparkle's customary `appcast.xml`, so nobody mistakes the feed for one Sparkle reads. The app
verifies the signature with CryptoKit's `Curve25519.Signing`, which is Ed25519.

The key comes from a path argument and nowhere else. It never reads the Keychain, and it refuses
to sign with a key whose public half differs from the `DowntimerUpdatePublicEDKey` sealed in the
archive, because a build carrying another key could verify none of the updates after it. Standard
library only, so it runs under managed_python3 with no venv: Ed25519 is implemented below, after
the reference implementation in RFC 8032 section 6 (IETF Trust, Simplified BSD License), and is
used for signing a file the operator already trusts, never for verifying anything received.

    tools/release_feed.py --archive build/release/Downtimer-0.2.0-20261224.0700.zip \\
        --key ~/keys/downtimer-ed25519 \\
        --url https://u.example/releases/0.2.0/20261224.0700/Downtimer-0.2.0-20261224.0700.zip \\
        --feed build/release/index.xml --notes build/release/release-notes.md
    tools/release_feed.py --key ~/keys/downtimer-ed25519 --public-key
    tools/release_feed.py --remove 20261226.0149 --feed /tmp/pull/index.xml \\
        --pointer /tmp/pull/latest.json --pointer-dmg --pointer-pkg

`--notes` is the build's CHANGELOG.md section, the file `tools/release.sh` writes for its GitHub
release, and becomes the item's `<description sparkle:format="plain-text">`, in CDATA. Plain text
and not HTML: the app shows it as text and never renders it, so nothing in it can link or run
anything, and Sparkle 2.4 and later show a `plain-text` description as text too. Older builds of
the app, and AutoPkg's `SparkleUpdateInfoProvider`, which reads only the enclosure and versions
unless a recipe asks for the description, ignore it. Items already in the feed keep theirs.

`--remove` pulls one build's item out of the feed and signs nothing, so it needs no key. Each item's
`sparkle:edSignature` covers its own zip's bytes and nothing else, so the items it keeps are written
back unchanged and still verify. With `--pointer` it also writes `releases/latest.json` for the
build that is newest once the pulled one is gone, as `tools/release.sh` writes it.
"""

import argparse
import base64
import email.utils
import hashlib
import json
import os
import plistlib
import sys
import tempfile
import urllib.parse
import xml.etree.ElementTree as ElementTree
import zipfile
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape, quoteattr

# Ascending in the order each can first be met; argparse's own usage error is 2.
EXIT_KEY_UNREADABLE = 3
EXIT_ARCHIVE_UNREADABLE = 4
EXIT_ARCHIVE_INFO_INCOMPLETE = 5
EXIT_KEY_MISMATCH = 6
EXIT_FEED_UNREADABLE = 7
EXIT_BUILD_NOT_IN_FEED = 8
EXIT_FEED_WOULD_BE_EMPTY = 9
EXIT_POINTER_UNNAMEABLE = 10
EXIT_POINTER_WRITE_FAILED = 11
EXIT_NOTES_UNREADABLE = 12
EXIT_FEED_WRITE_FAILED = 13

# The feed's file name, and where it is written when --feed is not given. tools/release.sh passes
# --feed itself, after fetching the live copy there.
FEED_FILE_NAME = "index.xml"
DEFAULT_FEED = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "build", FEED_FILE_NAME
)
# The PKCS#8 DER prefix `openssl genpkey -algorithm ed25519` writes before the 32-byte seed.
PKCS8_ED25519_PREFIX = bytes.fromhex("302e020100300506032b657004220420")
PEM_HEADER = "-----BEGIN PRIVATE KEY-----"
# The app bundle's path inside the archive `ditto -c -k --keepParent` writes.
ARCHIVE_INFO_PLIST = "Downtimer.app/Contents/Info.plist"
PUBLIC_KEY_INFO_KEY = "DowntimerUpdatePublicEDKey"
SPARKLE_NAMESPACE = "http://www.andymatuschak.org/xml-namespaces/sparkle"
FEED_TITLE = "Downtimer"
# The item fields this tool reads back from an existing feed and writes again. It owns the feed,
# so anything else in an item is not preserved.
ITEM_FIELDS = (
    "title",
    "pubDate",
    "version",
    "shortVersionString",
    "minimumSystemVersion",
    "description",
)
# Sparkle 2.4's attribute for a description shown as text rather than rendered as HTML.
DESCRIPTION_FORMAT = "plain-text"


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--key", help="Ed25519 private key file: base64 seed or PEM")
    parser.add_argument("--public-key", action="store_true", help="print the key's public half")
    parser.add_argument("--archive", help="the zipped Downtimer.app to sign")
    parser.add_argument("--url", help="where the archive will be downloaded from")
    parser.add_argument("--remove", metavar="BUILD", help="pull this build's item from the feed")
    parser.add_argument(
        "--pointer", help="with --remove: write latest.json here for the newest build left"
    )
    parser.add_argument(
        "--pointer-dmg",
        action="store_true",
        help="with --pointer: that build has a disk image beside its zip (not a --no-dmg build)",
    )
    parser.add_argument(
        "--pointer-pkg",
        action="store_true",
        help="with --pointer: that build has an installer package beside its zip",
    )
    parser.add_argument(
        "--feed",
        default=DEFAULT_FEED,
        help="the feed file to write; created when absent (default: build/{})".format(
            FEED_FILE_NAME
        ),
    )
    parser.add_argument("--date", help="the item's pubDate, RFC 2822 (default: now, UTC)")
    parser.add_argument(
        "--notes", help="the build's CHANGELOG.md section, written as the item's description"
    )
    args = parser.parse_args(argv)
    if args.remove is not None:
        if args.archive or args.url or args.public_key or args.notes:
            parser.error("--remove takes no --archive, --url, --public-key or --notes")
        if (args.pointer_dmg or args.pointer_pkg) and not args.pointer:
            parser.error("--pointer-dmg and --pointer-pkg need --pointer")
        return remove_build(
            args.remove, args.feed, args.pointer, args.pointer_dmg, args.pointer_pkg
        )
    if args.pointer or args.pointer_dmg or args.pointer_pkg:
        parser.error("--pointer, --pointer-dmg and --pointer-pkg go with --remove")
    if not args.key:
        parser.error("--key is required unless --remove is given")
    if not args.public_key and not (args.archive and args.url):
        parser.error("--archive and --url are required unless --public-key is given")
    try:
        seed = read_private_key(args.key)
    except (OSError, ValueError) as key_error:
        print("FATAL: key {}: {}".format(args.key, key_error), file=sys.stderr)
        return EXIT_KEY_UNREADABLE
    public_key = base64.b64encode(public_key_from_seed(seed)).decode("ascii")
    if args.public_key:
        print(public_key)
        return 0
    try:
        with open(args.archive, "rb") as handle:
            archive = handle.read()
        info = archive_info(args.archive)
    except (OSError, zipfile.BadZipFile, KeyError) as archive_error:
        print("FATAL: archive {}: {}".format(args.archive, archive_error), file=sys.stderr)
        return EXIT_ARCHIVE_UNREADABLE
    missing = [
        key
        for key in ("CFBundleVersion", "CFBundleShortVersionString", "LSMinimumSystemVersion")
        if not isinstance(info.get(key), str) or not info.get(key)
    ]
    if missing:
        print("FATAL: {} lacks {}".format(ARCHIVE_INFO_PLIST, ", ".join(missing)), file=sys.stderr)
        return EXIT_ARCHIVE_INFO_INCOMPLETE
    sealed_key = info.get(PUBLIC_KEY_INFO_KEY, "")
    if sealed_key != public_key:
        print(
            "FATAL: the archive's {} is {!r}, and this key's public half is {}; a build that "
            "cannot verify the next update is not released".format(
                PUBLIC_KEY_INFO_KEY, sealed_key, public_key
            ),
            file=sys.stderr,
        )
        return EXIT_KEY_MISMATCH
    signature = base64.b64encode(sign(seed, archive)).decode("ascii")
    item: Dict[str, str] = {
        "title": "Downtimer {}".format(info["CFBundleShortVersionString"]),
        "pubDate": args.date or email.utils.formatdate(usegmt=True),
        "version": str(info["CFBundleVersion"]),
        "shortVersionString": str(info["CFBundleShortVersionString"]),
        "minimumSystemVersion": str(info["LSMinimumSystemVersion"]),
        "url": args.url,
        "length": str(len(archive)),
        "edSignature": signature,
    }
    try:
        existing = read_feed_items(args.feed)
    except (OSError, ElementTree.ParseError, ValueError) as feed_error:
        print("FATAL: feed {}: {}".format(args.feed, feed_error), file=sys.stderr)
        return EXIT_FEED_UNREADABLE
    if args.notes:
        try:
            with open(args.notes, encoding="utf-8") as handle:
                item["description"] = handle.read().strip()
        except (OSError, UnicodeDecodeError) as notes_error:
            print("FATAL: notes {}: {}".format(args.notes, notes_error), file=sys.stderr)
            return EXIT_NOTES_UNREADABLE
    # Newest first, and one item per build: re-signing a build replaces its item.
    items = [item] + [kept for kept in existing if kept.get("version") != item["version"]]
    try:
        write_atomically(args.feed, render_feed(items))
    except OSError as write_error:
        print("FATAL: feed {}: {}".format(args.feed, write_error), file=sys.stderr)
        return EXIT_FEED_WRITE_FAILED
    print(
        "{} build {} signed, {} bytes, into {}".format(
            item["shortVersionString"], item["version"], item["length"], args.feed
        )
    )
    return 0


def remove_build(
    build: str, feed: str, pointer: Optional[str], pointer_dmg: bool, pointer_pkg: bool
) -> int:
    """Writes the feed without `build`'s item, the other items as they were read; nothing is
    re-signed, since each item's signature covers its own zip alone."""
    try:
        existing = read_feed_items(feed)
    except (OSError, ElementTree.ParseError, ValueError) as feed_error:
        print("FATAL: feed {}: {}".format(feed, feed_error), file=sys.stderr)
        return EXIT_FEED_UNREADABLE
    kept = [item for item in existing if item.get("version") != build]
    if len(kept) == len(existing):
        listed = ", ".join(item.get("version", "?") for item in existing) or "none"
        message = "FATAL: {} has no item for build {}, and the builds it lists are: {}"
        print(message.format(feed, build, listed), file=sys.stderr)
        return EXIT_BUILD_NOT_IN_FEED
    if not kept:
        print(
            "FATAL: build {} is the only item in {}, and a feed with no item is not written: "
            "publish the build that replaces it first".format(build, feed),
            file=sys.stderr,
        )
        return EXIT_FEED_WOULD_BE_EMPTY
    # The newest by build number, as the updater decides it, not by position: re-signing an
    # older build puts its item first. Items whose build is not a build number are left out.
    numbered = [item for item in kept if build_key(item.get("version", "")) is not None]
    # max() over the build-number tuples, and an empty item when no build is a build number.
    newest = max(numbered, key=lambda item: build_key(item["version"]) or (), default={})
    newest_key = build_key(newest.get("version", ""))
    newest_build = newest.get("version", "none")
    pointer_text = ""
    if pointer:
        zip_path = urllib.parse.urlparse(newest.get("url", "")).path
        if (
            not zip_path.startswith("/releases/")
            or not zip_path.endswith(".zip")
            or ".." in zip_path
        ):
            message = "FATAL: the newest build left, {}, has no zip under /releases/ ({!r}) to name"
            print(message.format(newest_build, zip_path), file=sys.stderr)
            return EXIT_POINTER_UNNAMEABLE
        # tools/release.sh's printf, field for field: the disk image and the package beside the
        # zip, or null for each the build does not have.
        dmg_path = zip_path[: -len(".zip")] + ".dmg" if pointer_dmg else None
        pkg_path = zip_path[: -len(".zip")] + ".pkg" if pointer_pkg else None
        fields = {"version": newest.get("shortVersionString", ""), "build": newest_build}
        archives = {"zip": zip_path, "dmg": dmg_path, "pkg": pkg_path}
        pointer_text = json.dumps({**fields, **archives}) + "\n"
        # Before the feed: a pointer that fails leaves the build in the feed, so a rerun works.
        try:
            write_atomically(pointer, pointer_text)
        except OSError as write_error:
            print("FATAL: pointer {}: {}".format(pointer, write_error), file=sys.stderr)
            return EXIT_POINTER_WRITE_FAILED
    try:
        write_atomically(feed, render_feed(kept))
    except OSError as write_error:
        print("FATAL: feed {}: {}".format(feed, write_error), file=sys.stderr)
        return EXIT_FEED_WRITE_FAILED
    message = "build {} removed from {}, {} left, the newest now build {}"
    print(message.format(build, feed, len(kept), newest_build))
    if pointer:
        print("{} names build {}: {}".format(pointer, newest_build, pointer_text.strip()))
    removed_key = build_key(build)
    if removed_key is not None and (newest_key is None or removed_key > newest_key):
        still = "Downtimer.dmg and Downtimer.pkg"
        still = still if pointer else "releases/latest.json, " + still
        print("build {} was the newest, and {} may still name it".format(build, still))
    return 0


def build_key(build: str) -> Optional[Tuple[int, ...]]:
    """Period-separated integers, as the updater's `BuildNumber` orders them; None otherwise.
    Trailing zeros are dropped, since `BuildNumber` pads the shorter side with zeros."""
    parts = build.split(".")
    if not all(part.isdigit() for part in parts):
        return None
    numbers = [int(part) for part in parts]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def read_private_key(path: str) -> bytes:
    """The 32-byte Ed25519 seed from a file: base64 of the seed, or an unencrypted PKCS#8 PEM."""
    with open(path) as handle:
        text = handle.read().strip()
    if text.startswith(PEM_HEADER):
        # The base64 body between the BEGIN and END lines.
        body = "".join(line for line in text.splitlines() if not line.startswith("-----"))
        der = base64.b64decode(body, validate=True)
        if len(der) != len(PKCS8_ED25519_PREFIX) + 32 or not der.startswith(PKCS8_ED25519_PREFIX):
            raise ValueError("not an unencrypted Ed25519 PKCS#8 key")
        return der[len(PKCS8_ED25519_PREFIX) :]
    seed = base64.b64decode(text, validate=True)
    if len(seed) != 32:
        raise ValueError("a base64 seed decodes to 32 bytes, this to {}".format(len(seed)))
    return seed


# Ed25519 over edwards25519, RFC 8032 section 5.1, in extended coordinates (X, Y, Z, T).
FIELD_PRIME = 2**255 - 19
GROUP_ORDER = 2**252 + 27742317777372353535851937790883648493
CURVE_D = -121665 * pow(121666, FIELD_PRIME - 2, FIELD_PRIME) % FIELD_PRIME
SQRT_MINUS_ONE = pow(2, (FIELD_PRIME - 1) // 4, FIELD_PRIME)
Point = Tuple[int, int, int, int]


def public_key_from_seed(seed: bytes) -> bytes:
    scalar, _prefix = expand_seed(seed)
    return compress(multiply(scalar, base_point()))


def expand_seed(seed: bytes) -> Tuple[int, bytes]:
    digest = hashlib.sha512(seed).digest()
    # Clamped: the low three bits cleared, bit 254 set, bit 255 cleared.
    scalar = int.from_bytes(digest[:32], "little") & ((1 << 254) - 8) | (1 << 254)
    return scalar, digest[32:]


def base_point() -> Point:
    y = 4 * pow(5, FIELD_PRIME - 2, FIELD_PRIME) % FIELD_PRIME
    x = recover_x(y, 0)
    if x is None:
        raise ArithmeticError("edwards25519 base point")
    return (x, y, 1, x * y % FIELD_PRIME)


def recover_x(y: int, sign_bit: int) -> Optional[int]:
    if y >= FIELD_PRIME:
        return None
    x_squared = (y * y - 1) * pow(CURVE_D * y * y + 1, FIELD_PRIME - 2, FIELD_PRIME)
    if x_squared % FIELD_PRIME == 0:
        return None if sign_bit else 0
    x = pow(x_squared, (FIELD_PRIME + 3) // 8, FIELD_PRIME)
    if (x * x - x_squared) % FIELD_PRIME != 0:
        x = x * SQRT_MINUS_ONE % FIELD_PRIME
    if (x * x - x_squared) % FIELD_PRIME != 0:
        return None
    return FIELD_PRIME - x if (x & 1) != sign_bit else x


def multiply(scalar: int, point: Point) -> Point:
    """Double-and-add. Not constant time, which is acceptable for a release tool run by hand."""
    result: Point = (0, 1, 1, 0)
    while scalar > 0:
        if scalar & 1:
            result = add(result, point)
        point = add(point, point)
        scalar >>= 1
    return result


def add(first: Point, second: Point) -> Point:
    prime = FIELD_PRIME
    a = (first[1] - first[0]) * (second[1] - second[0]) % prime
    b = (first[1] + first[0]) * (second[1] + second[0]) % prime
    c = 2 * first[3] * second[3] * CURVE_D % prime
    d = 2 * first[2] * second[2] % prime
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % prime, g * h % prime, f * g % prime, e * h % prime)


def compress(point: Point) -> bytes:
    z_inverse = pow(point[2], FIELD_PRIME - 2, FIELD_PRIME)
    x = point[0] * z_inverse % FIELD_PRIME
    y = point[1] * z_inverse % FIELD_PRIME
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def archive_info(path: str) -> Dict[str, object]:
    """The app's Info.plist, read out of the zip without unpacking it."""
    with zipfile.ZipFile(path) as archive:
        loaded = plistlib.loads(archive.read(ARCHIVE_INFO_PLIST))
    if not isinstance(loaded, dict):
        raise KeyError(ARCHIVE_INFO_PLIST + " is not a dictionary")
    return loaded


def sign(seed: bytes, message: bytes) -> bytes:
    """RFC 8032 section 5.1.6. Deterministic, so the same key and bytes give the same signature."""
    scalar, prefix = expand_seed(seed)
    public = compress(multiply(scalar, base_point()))
    nonce = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % GROUP_ORDER
    commitment = compress(multiply(nonce, base_point()))
    challenge = hashlib.sha512(commitment + public + message).digest()
    challenge_scalar = int.from_bytes(challenge, "little") % GROUP_ORDER
    proof = (nonce + challenge_scalar * scalar) % GROUP_ORDER
    return commitment + proof.to_bytes(32, "little")


def verify(public: bytes, message: bytes, signature: bytes) -> bool:
    """RFC 8032 section 5.1.7, for the tests and nothing else; the app verifies with CryptoKit."""
    if len(public) != 32 or len(signature) != 64:
        return False
    decoded = decompress(public)
    commitment = decompress(signature[:32])
    proof = int.from_bytes(signature[32:], "little")
    if decoded is None or commitment is None or proof >= GROUP_ORDER:
        return False
    challenge = hashlib.sha512(signature[:32] + public + message).digest()
    challenge_scalar = int.from_bytes(challenge, "little") % GROUP_ORDER
    left = multiply(proof, base_point())
    right = add(commitment, multiply(challenge_scalar, decoded))
    return compress(left) == compress(right)


def decompress(encoded: bytes) -> Optional[Point]:
    value = int.from_bytes(encoded, "little")
    sign_bit = value >> 255
    y = value & ((1 << 255) - 1)
    x = recover_x(y, sign_bit)
    if x is None:
        return None
    return (x, y, 1, x * y % FIELD_PRIME)


def read_feed_items(path: str) -> List[Dict[str, str]]:
    """The items of a feed this tool wrote before, newest first; none when the file is absent.
    ValueError for a file that parses and is not an appcast, an `<rss>` root with a `<channel>`:
    a front end's page answered with 200 is not the live feed, and a feed written from it would
    drop every earlier item."""
    if not os.path.exists(path):
        return []
    tree = ElementTree.parse(path)
    root = tree.getroot()
    if root.tag != "rss" or root.find("channel") is None:
        message = "not an appcast: the root is <{}>, not <rss> with a <channel>"
        raise ValueError(message.format(root.tag))
    items: List[Dict[str, str]] = []
    for element in tree.getroot().iter("item"):
        item: Dict[str, str] = {}
        for field in ITEM_FIELDS:
            # Sparkle's fields are namespaced; RSS's own (title, pubDate) are not.
            found = element.find(field)
            if found is None:
                found = element.find("{{{}}}{}".format(SPARKLE_NAMESPACE, field))
            if found is not None and found.text:
                item[field] = found.text
        enclosure = element.find("enclosure")
        if enclosure is not None:
            item["url"] = enclosure.get("url", "")
            item["length"] = enclosure.get("length", "")
            item["edSignature"] = enclosure.get("{{{}}}edSignature".format(SPARKLE_NAMESPACE), "")
        items.append(item)
    return items


def render_feed(items: List[Dict[str, str]]) -> str:
    """Rendered by hand rather than by ElementTree, so the bytes are stable and the prefix is
    `sparkle:`, which is what Sparkle's own tools write and what a person reading it expects."""
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<rss version="2.0" xmlns:sparkle={}>'.format(quoteattr(SPARKLE_NAMESPACE)),
        "  <channel>",
        "    <title>{}</title>".format(escape(FEED_TITLE)),
    ]
    for item in items:
        lines += [
            "    <item>",
            "      <title>{}</title>".format(escape(item.get("title", ""))),
            "      <pubDate>{}</pubDate>".format(escape(item.get("pubDate", ""))),
            "      <sparkle:version>{}</sparkle:version>".format(escape(item.get("version", ""))),
            "      <sparkle:shortVersionString>{}</sparkle:shortVersionString>".format(
                escape(item.get("shortVersionString", ""))
            ),
            "      <sparkle:minimumSystemVersion>{}</sparkle:minimumSystemVersion>".format(
                escape(item.get("minimumSystemVersion", ""))
            ),
        ]
        description = item.get("description", "").strip()
        if description:
            lines.append(
                "      <description sparkle:format={}>{}</description>".format(
                    quoteattr(DESCRIPTION_FORMAT), cdata(description)
                )
            )
        lines += [
            '      <enclosure url={} length={} type="application/octet-stream" '
            "sparkle:edSignature={}/>".format(
                quoteattr(item.get("url", "")),
                quoteattr(item.get("length", "")),
                quoteattr(item.get("edSignature", "")),
            ),
            "    </item>",
        ]
    lines += ["  </channel>", "</rss>", ""]
    return "\n".join(lines)


def cdata(text: str) -> str:
    """`text` as CDATA. A `]]>` inside it is split across two sections, and characters XML 1.0
    does not allow, such as NUL, are dropped, so any changelog text gives a feed that parses."""
    # Every character but the C0 controls other than tab, newline and return, and U+FFFE/U+FFFF.
    allowed = "".join(
        character
        for character in text
        if character in "\t\n\r" or (ord(character) >= 0x20 and character not in "\ufffe\uffff")
    )
    return "<![CDATA[" + allowed.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def write_atomically(path: str, text: str) -> None:
    """Temp file beside the target, then a rename, so a host serving the feed never sends half."""
    directory = os.path.dirname(os.path.abspath(path))
    handle, temporary = tempfile.mkstemp(prefix=".feed.", dir=directory)
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
