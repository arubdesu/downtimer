"""tools/release_feed.py: the Ed25519 it signs with, the key files it reads, and the feed it writes.

The signature is checked against RFC 8032's own test vectors, so the Swift side, which verifies with
CryptoKit, and this side agree on Ed25519 by construction rather than by trusting each other. The
feed and archive under `app/Tests/DowntimerTests/Fixtures` are this tool's output for RFC 8032's
first key; `UpdaterTests` parses and verifies the same files, which is the cross-language check.
Regenerate them, after a deliberate format change, with:

    PYTHONPATH=tests python3 -c "import test_release_feed as t; t.write_fixtures()"
"""

import base64
import contextlib
import io
import os
import plistlib
import shutil
import sys
import tempfile
import unittest
import zipfile
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import release_feed  # noqa: E402  pylint: disable=wrong-import-position

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(REPO_ROOT, "app", "Tests", "DowntimerTests", "Fixtures")
# RFC 8032 section 7.1, tests 1 to 3: secret key, public key, message, signature.
RFC_VECTORS: List[Tuple[str, str, str, str]] = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bac"
        "c61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e"
        "458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290"
        "ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]
RFC_SEED = bytes.fromhex(RFC_VECTORS[0][0])
RFC_PUBLIC = base64.b64encode(bytes.fromhex(RFC_VECTORS[0][1])).decode("ascii")
FIXTURE_URL = "https://updates.example.com/Downtimer-0.2.0.zip"
FIXTURE_DATE = "Sat, 12 Dec 2026 00:00:00 GMT"


def fixture_info(public_key: str = RFC_PUBLIC) -> Dict[str, object]:
    return {
        "CFBundleIdentifier": "com.github.arubdesu.downtimer",
        "CFBundleVersion": "20261212.1200",
        "CFBundleShortVersionString": "0.2.0",
        "LSMinimumSystemVersion": "13.0",
        "DowntimerUpdatePublicEDKey": public_key,
    }


def archive_bytes(info: Dict[str, object]) -> bytes:
    """A zip laid out as `ditto -c -k --keepParent` lays one out, fixed times keeping it stable."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        entry = zipfile.ZipInfo(release_feed.ARCHIVE_INFO_PLIST, date_time=(2026, 12, 12, 0, 0, 0))
        archive.writestr(entry, plistlib.dumps(info, sort_keys=True))
    return buffer.getvalue()


def write_fixtures() -> None:
    """Writes the archive and the feed `UpdaterTests` reads; see the module docstring."""
    os.makedirs(FIXTURES, exist_ok=True)
    archive = os.path.join(FIXTURES, "update-archive.zip")
    with open(archive, "wb") as handle:
        handle.write(archive_bytes(fixture_info()))
    key = os.path.join(tempfile.mkdtemp(dir="/tmp"), "key")
    with open(key, "w") as handle:
        handle.write(base64.b64encode(RFC_SEED).decode("ascii"))
    feed = os.path.join(FIXTURES, "update-feed.xml")
    if os.path.exists(feed):
        os.unlink(feed)
    arguments = ["--key", key, "--archive", archive, "--url", FIXTURE_URL, "--feed", feed]
    release_feed.main(arguments + ["--date", FIXTURE_DATE])
    shutil.rmtree(os.path.dirname(key))


class Ed25519Tests(unittest.TestCase):
    def test_signatures_match_the_rfc_vectors(self) -> None:
        for secret, public, message, signature in RFC_VECTORS:
            seed = bytes.fromhex(secret)
            self.assertEqual(release_feed.public_key_from_seed(seed).hex(), public)
            self.assertEqual(release_feed.sign(seed, bytes.fromhex(message)).hex(), signature)

    def test_verify_accepts_the_rfc_signature_and_rejects_any_change(self) -> None:
        secret, public, message, signature = RFC_VECTORS[2]
        key, body, signed = bytes.fromhex(public), bytes.fromhex(message), bytes.fromhex(signature)
        self.assertTrue(release_feed.verify(key, body, signed))
        self.assertFalse(release_feed.verify(key, body + b"\0", signed))
        tampered = bytes([signed[0] ^ 1]) + signed[1:]
        self.assertFalse(release_feed.verify(key, body, tampered))
        other_key = bytes.fromhex(RFC_VECTORS[0][1])
        self.assertFalse(release_feed.verify(other_key, body, signed))
        del secret


class ToolTests(unittest.TestCase):
    def setUp(self) -> None:
        # Under /tmp, as a throwaway key should be; never a real key, never the Keychain.
        self.directory = tempfile.mkdtemp(dir="/tmp", prefix="release-feed-test.")
        self.addCleanup(shutil.rmtree, self.directory)
        self.key = self.path("key")
        with open(self.key, "w") as handle:
            handle.write(base64.b64encode(RFC_SEED).decode("ascii") + "\n")
        self.archive = self.path("Downtimer.zip")
        self.feed = self.path("index.xml")

    def path(self, name: str) -> str:
        return os.path.join(self.directory, name)

    def write_archive(self, info: Dict[str, object]) -> bytes:
        data = archive_bytes(info)
        with open(self.archive, "wb") as handle:
            handle.write(data)
        return data

    def run_tool(self, *extra: str) -> Tuple[int, str]:
        arguments = ["--key", self.key, "--archive", self.archive, "--url", FIXTURE_URL]
        arguments += ["--feed", self.feed, "--date", FIXTURE_DATE] + list(extra)
        errors = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            status = release_feed.main(arguments)
        return status, errors.getvalue()

    def test_the_item_is_signed_and_read_from_the_archives_info(self) -> None:
        data = self.write_archive(fixture_info())
        self.assertEqual(self.run_tool(), (0, ""))
        items = release_feed.read_feed_items(self.feed)
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["version"], "20261212.1200")
        self.assertEqual(item["shortVersionString"], "0.2.0")
        self.assertEqual(item["minimumSystemVersion"], "13.0")
        self.assertEqual(item["length"], str(len(data)))
        self.assertEqual(item["url"], FIXTURE_URL)
        signature = base64.b64decode(item["edSignature"])
        public = base64.b64decode(RFC_PUBLIC)
        self.assertTrue(release_feed.verify(public, data, signature))
        self.assertFalse(release_feed.verify(public, data + b"x", signature))

    def test_a_pem_key_signs_the_same(self) -> None:
        der = release_feed.PKCS8_ED25519_PREFIX + RFC_SEED
        with open(self.key, "w") as handle:
            body = base64.b64encode(der).decode("ascii")
            pem = "-----BEGIN PRIVATE KEY-----\n{}\n-----END PRIVATE KEY-----\n"
            handle.write(pem.format(body))
        self.assertEqual(release_feed.read_private_key(self.key), RFC_SEED)

    def test_an_unreadable_key_stops_before_the_archive_is_read(self) -> None:
        with open(self.key, "w") as handle:
            handle.write("not a key")
        status, errors = self.run_tool()
        self.assertEqual(status, release_feed.EXIT_KEY_UNREADABLE)
        self.assertIn("FATAL: key", errors)
        self.assertFalse(os.path.exists(self.feed))

    def test_a_key_that_differs_from_the_sealed_one_signs_nothing(self) -> None:
        other = base64.b64encode(bytes.fromhex(RFC_VECTORS[1][1])).decode("ascii")
        self.write_archive(fixture_info(public_key=other))
        status, errors = self.run_tool()
        self.assertEqual(status, release_feed.EXIT_KEY_MISMATCH)
        self.assertIn(other, errors)
        self.assertFalse(os.path.exists(self.feed))

    def test_an_archive_without_a_build_is_refused(self) -> None:
        info = fixture_info()
        del info["CFBundleVersion"]
        self.write_archive(info)
        status, errors = self.run_tool()
        self.assertEqual(status, release_feed.EXIT_ARCHIVE_INFO_INCOMPLETE)
        self.assertIn("CFBundleVersion", errors)

    def test_an_existing_file_that_is_not_an_appcast_is_refused(self) -> None:
        # A 200 from a front end (an HTML page, a JSON error) parses as XML or not at all; either
        # way it is not the live feed, and a feed written from it would drop every earlier item.
        self.write_archive(fixture_info())
        for body in ("<html><body>Just a moment...</body></html>", '<rss version="2.0"/>'):
            with open(self.feed, "w") as handle:
                handle.write(body)
            status, errors = self.run_tool()
            self.assertEqual(status, release_feed.EXIT_FEED_UNREADABLE, body)
            self.assertIn("not an appcast", errors)
            with open(self.feed) as handle:
                self.assertEqual(handle.read(), body, "nothing is written over it")

    def test_a_new_build_is_prepended_and_a_resigned_build_replaced(self) -> None:
        self.write_archive(fixture_info())
        self.assertEqual(self.run_tool()[0], 0)
        newer = fixture_info()
        newer["CFBundleVersion"] = "20261213.0900"
        self.write_archive(newer)
        self.assertEqual(self.run_tool()[0], 0)
        self.assertEqual(self.run_tool()[0], 0)
        builds = [item["version"] for item in release_feed.read_feed_items(self.feed)]
        self.assertEqual(builds, ["20261213.0900", "20261212.1200"])

    def test_a_versioned_enclosure_leaves_a_flat_earlier_item_byte_for_byte(self) -> None:
        # The live 0.1.0 item, published at the bucket's root before releases/ existed.
        self.write_archive(fixture_info())
        self.assertEqual(self.run_tool()[0], 0)
        with open(self.feed) as handle:
            before = handle.read()
        earlier_item = before[
            before.index("    <item>") : before.index("    </item>") + len("    </item>")
        ]
        self.assertIn(FIXTURE_URL, earlier_item)
        newer = fixture_info()
        newer["CFBundleVersion"] = "20261226.0700"
        self.write_archive(newer)
        versioned = "https://updates.example.com/releases/0.2.0/20261226.0700/Downtimer.zip"
        arguments = ["--key", self.key, "--archive", self.archive, "--url", versioned]
        arguments += ["--feed", self.feed, "--date", FIXTURE_DATE]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(release_feed.main(arguments), 0)
        with open(self.feed) as handle:
            after = handle.read()
        items = release_feed.read_feed_items(self.feed)
        self.assertEqual([item["url"] for item in items], [versioned, FIXTURE_URL])
        self.assertTrue(after.endswith(earlier_item + "\n  </channel>\n</rss>\n"), after)

    def publish(self, build: str, url: str, notes: str = "") -> None:
        """Signs a build into the feed, as a release does, with `notes` as its section if given."""
        info = fixture_info()
        info["CFBundleVersion"] = build
        self.write_archive(info)
        arguments = ["--key", self.key, "--archive", self.archive, "--url", url]
        arguments += ["--feed", self.feed, "--date", FIXTURE_DATE]
        if notes:
            arguments += ["--notes", self.write_notes(notes)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(release_feed.main(arguments), 0)

    def write_notes(self, text: str) -> str:
        path = self.path("release-notes.md")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def remove(self, *arguments: str) -> Tuple[int, str, str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = release_feed.main(["--remove", *arguments, "--feed", self.feed])
        return status, output.getvalue(), errors.getvalue()

    def versioned(self, build: str) -> str:
        return "https://updates.example.com/releases/0.2.0/{0}/Downtimer-0.2.0-{0}.zip".format(
            build
        )

    def publish_three(self) -> str:
        """The flat 0.1.0 item, then two versioned builds; the feed's text before any removal."""
        self.publish("20261212.1200", FIXTURE_URL)
        self.publish("20261226.0149", self.versioned("20261226.0149"))
        self.publish("20261226.1050", self.versioned("20261226.1050"))
        with open(self.feed) as handle:
            return handle.read()

    def test_removing_the_newest_build_leaves_every_other_item_byte_for_byte(self) -> None:
        before = self.publish_three()
        status, output, errors = self.remove("20261226.1050")
        self.assertEqual((status, errors), (0, ""))
        self.assertIn("the newest now build 20261226.0149", output)
        still = "releases/latest.json, Downtimer.dmg and Downtimer.pkg may still name it"
        self.assertIn(still, output)
        with open(self.feed) as handle:
            after = handle.read()
        removed = before[
            before.index("    <item>") : before.index("    </item>") + len("    </item>\n")
        ]
        self.assertIn("20261226.1050", removed)
        self.assertEqual(after, before.replace(removed, ""))
        builds = [item["version"] for item in release_feed.read_feed_items(self.feed)]
        self.assertEqual(builds, ["20261226.0149", "20261212.1200"])

    def test_a_kept_items_signature_still_verifies_its_own_zip(self) -> None:
        # Each signature covers its own zip alone, so removing another item changes no signature.
        self.publish("20261212.1200", FIXTURE_URL)
        with open(self.archive, "rb") as handle:
            kept_zip = handle.read()
        self.publish("20261226.1050", self.versioned("20261226.1050"))
        self.assertEqual(self.remove("20261226.1050")[0], 0)
        (item,) = release_feed.read_feed_items(self.feed)
        public = base64.b64decode(RFC_PUBLIC)
        signature = base64.b64decode(item["edSignature"])
        self.assertTrue(release_feed.verify(public, kept_zip, signature))

    def test_removing_an_older_build_says_nothing_about_the_pointer(self) -> None:
        self.publish_three()
        status, output, _ = self.remove("20261226.0149")
        self.assertEqual(status, 0)
        self.assertIn("the newest now build 20261226.1050", output)
        self.assertNotIn("may still name it", output)

    def test_removal_needs_no_key_and_refuses_signing_arguments(self) -> None:
        self.publish_three()
        os.unlink(self.key)
        self.assertEqual(self.remove("20261226.0149")[0], 0)
        refused = (["--archive", self.archive], ["--url", FIXTURE_URL], ["--public-key"])
        for extra in refused + (["--notes", self.archive],):
            with (
                self.assertRaises(SystemExit) as stopped,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                release_feed.main(["--remove", "20261226.1050", "--feed", self.feed, *extra])
            self.assertEqual(stopped.exception.code, 2, extra)
        usage_errors = (
            ["--archive", self.archive, "--url", FIXTURE_URL],
            ["--key", self.key, "--archive", self.archive, "--url", FIXTURE_URL, "--pointer", "x"],
            ["--remove", "20261226.1050", "--pointer-dmg"],
            ["--remove", "20261226.1050", "--pointer-pkg"],
        )
        for arguments in usage_errors:
            with (
                self.assertRaises(SystemExit) as stopped,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                release_feed.main(arguments + ["--feed", self.feed])
            self.assertEqual(stopped.exception.code, 2, arguments)

    def test_a_build_the_feed_lacks_is_refused_and_nothing_written(self) -> None:
        before = self.publish_three()
        status, _, errors = self.remove("20261227.0000")
        self.assertEqual(status, release_feed.EXIT_BUILD_NOT_IN_FEED)
        self.assertIn("20261226.1050, 20261226.0149, 20261212.1200", errors)
        with open(self.feed) as handle:
            self.assertEqual(handle.read(), before)

    def test_a_feed_that_is_not_an_appcast_is_refused_before_removal(self) -> None:
        with open(self.feed, "w") as handle:
            handle.write("<html><body>Just a moment...</body></html>")
        status, _, errors = self.remove("20261226.1050")
        self.assertEqual(status, release_feed.EXIT_FEED_UNREADABLE)
        self.assertIn("not an appcast", errors)

    def test_the_only_build_is_not_removed(self) -> None:
        self.publish("20261212.1200", FIXTURE_URL)
        with open(self.feed) as handle:
            before = handle.read()
        status, _, errors = self.remove("20261212.1200")
        self.assertEqual(status, release_feed.EXIT_FEED_WOULD_BE_EMPTY)
        self.assertIn("only item", errors)
        with open(self.feed) as handle:
            self.assertEqual(handle.read(), before)

    def test_the_pointer_names_the_newest_build_left_as_release_sh_writes_it(self) -> None:
        self.publish_three()
        # Re-signing the older build puts its item first: the newest is chosen by number.
        self.publish("20261226.0149", self.versioned("20261226.0149"))
        self.publish("20261227.0900", self.versioned("20261227.0900"))
        pointer = self.path("latest.json")
        status, output, errors = self.remove(
            "20261227.0900", "--pointer", pointer, "--pointer-dmg", "--pointer-pkg"
        )
        self.assertEqual((status, errors), (0, ""))
        self.assertIn("Downtimer.dmg and Downtimer.pkg may still name it", output)
        self.assertNotIn("latest.json,", output)
        folder = "/releases/0.2.0/20261226.1050/Downtimer-0.2.0-20261226.1050"
        expected = '{{"version": "0.2.0", "build": "20261226.1050", '
        expected += '"zip": "{0}.zip", "dmg": "{0}.dmg", "pkg": "{0}.pkg"}}\n'
        with open(pointer) as handle:
            self.assertEqual(handle.read(), expected.format(folder))

    def test_a_pointer_without_a_disk_image_names_null(self) -> None:
        self.publish_three()
        pointer = self.path("latest.json")
        self.assertEqual(self.remove("20261226.1050", "--pointer", pointer)[0], 0)
        with open(pointer) as handle:
            self.assertTrue(handle.read().endswith('"dmg": null, "pkg": null}\n'))

    def test_a_flat_newest_build_gets_no_pointer_and_the_feed_is_kept(self) -> None:
        self.publish("20261212.1200", FIXTURE_URL)
        self.publish("20261226.1050", self.versioned("20261226.1050"))
        with open(self.feed) as handle:
            before = handle.read()
        pointer = self.path("latest.json")
        status, _, errors = self.remove("20261226.1050", "--pointer", pointer)
        self.assertEqual(status, release_feed.EXIT_POINTER_UNNAMEABLE)
        self.assertIn("/Downtimer-0.2.0.zip", errors)
        self.assertFalse(os.path.exists(pointer))
        with open(self.feed) as handle:
            self.assertEqual(handle.read(), before)

    def test_a_feed_that_cannot_be_written_is_reported(self) -> None:
        self.publish_three()
        os.chmod(self.directory, 0o500)
        self.addCleanup(os.chmod, self.directory, 0o700)
        status, _, errors = self.remove("20261226.1050")
        self.assertEqual(status, release_feed.EXIT_FEED_WRITE_FAILED)
        self.assertIn("FATAL: feed", errors)

    def test_a_pointer_that_cannot_be_written_leaves_the_feed(self) -> None:
        before = self.publish_three()
        pointer = self.path("missing-folder/latest.json")
        status, _, errors = self.remove("20261226.1050", "--pointer", pointer)
        self.assertEqual(status, release_feed.EXIT_POINTER_WRITE_FAILED)
        self.assertIn("FATAL: pointer", errors)
        with open(self.feed) as handle:
            self.assertEqual(handle.read(), before, "the build stays, so a rerun can remove it")

    def test_build_numbers_order_as_the_updater_orders_them(self) -> None:
        self.assertEqual(release_feed.build_key("20261226.1050"), (20261226, 1050))
        self.assertEqual(release_feed.build_key("1.2.0"), release_feed.build_key("1.2"))
        self.assertEqual(release_feed.build_key("1.10"), (1, 10))
        for text in ("", "1..2", "1.2a", "-1"):
            self.assertIsNone(release_feed.build_key(text), text)

    def test_the_exit_codes_ascend_in_the_order_main_reaches_them(self) -> None:
        names = [
            "EXIT_KEY_UNREADABLE",
            "EXIT_ARCHIVE_UNREADABLE",
            "EXIT_ARCHIVE_INFO_INCOMPLETE",
            "EXIT_KEY_MISMATCH",
            "EXIT_FEED_UNREADABLE",
            "EXIT_BUILD_NOT_IN_FEED",
            "EXIT_FEED_WOULD_BE_EMPTY",
            "EXIT_POINTER_UNNAMEABLE",
            "EXIT_POINTER_WRITE_FAILED",
            "EXIT_NOTES_UNREADABLE",
            "EXIT_FEED_WRITE_FAILED",
        ]
        self.assertEqual([getattr(release_feed, name) for name in names], list(range(3, 14)))

    def test_the_notes_become_a_plain_text_description_in_cdata(self) -> None:
        notes = "- The nightly build `0.2.0 (20261212.1200)`.\n- A fix for <b>bold</b> & more.\n"
        self.publish("20261212.1200", FIXTURE_URL, notes)
        with open(self.feed) as handle:
            text = handle.read()
        expected = '<description sparkle:format="plain-text"><![CDATA[{}]]></description>'
        self.assertIn(expected.format(notes.strip()), text)
        (item,) = release_feed.read_feed_items(self.feed)
        self.assertEqual(item["description"], notes.strip())

    def test_the_description_leaves_the_enclosure_autopkg_reads_unchanged(self) -> None:
        self.publish("20261212.1200", FIXTURE_URL)
        with open(self.feed) as handle:
            plain = handle.read()
        self.publish("20261212.1200", FIXTURE_URL, "- Notes.")
        with open(self.feed) as handle:
            noted = handle.read()
        enclosure = [line for line in plain.splitlines() if "<enclosure " in line]
        self.assertEqual(enclosure, [line for line in noted.splitlines() if "<enclosure " in line])
        description = '      <description sparkle:format="plain-text">'
        description += "<![CDATA[- Notes.]]></description>"
        self.assertEqual(noted.replace(description + "\n", ""), plain)

    def test_any_changelog_text_gives_a_feed_that_parses(self) -> None:
        notes = "Ends ]]> early, has a NUL\x00 and <a href='x'>a link</a>"
        self.publish("20261212.1200", FIXTURE_URL, notes)
        (item,) = release_feed.read_feed_items(self.feed)
        self.assertEqual(item["description"], notes.replace("\x00", ""))

    def test_no_notes_writes_no_description(self) -> None:
        self.publish("20261212.1200", FIXTURE_URL)
        with open(self.feed) as handle:
            self.assertNotIn("<description", handle.read())
        self.publish("20261226.0149", self.versioned("20261226.0149"), "   \n")
        with open(self.feed) as handle:
            self.assertNotIn("<description", handle.read(), "blank notes are no notes")

    def test_items_already_in_the_feed_keep_their_notes(self) -> None:
        self.publish("20261212.1200", FIXTURE_URL, "- The first.")
        self.publish("20261226.0149", self.versioned("20261226.0149"), "- The second.")
        self.publish("20261226.1050", self.versioned("20261226.1050"))
        notes = [item.get("description") for item in release_feed.read_feed_items(self.feed)]
        self.assertEqual(notes, [None, "- The second.", "- The first."])
        self.assertEqual(self.remove("20261226.1050")[0], 0)
        notes = [item.get("description") for item in release_feed.read_feed_items(self.feed)]
        self.assertEqual(notes, ["- The second.", "- The first."])

    def test_unreadable_notes_stop_before_the_feed_is_written(self) -> None:
        self.write_archive(fixture_info())
        status, errors = self.run_tool("--notes", self.path("missing.md"))
        self.assertEqual(status, release_feed.EXIT_NOTES_UNREADABLE)
        self.assertIn("FATAL: notes", errors)
        self.assertFalse(os.path.exists(self.feed))

    def test_the_committed_fixtures_are_this_tools_output(self) -> None:
        with open(os.path.join(FIXTURES, "update-archive.zip"), "rb") as handle:
            self.assertEqual(handle.read(), archive_bytes(fixture_info()))
        self.write_archive(fixture_info())
        self.assertEqual(self.run_tool()[0], 0)
        with open(self.feed) as generated, open(os.path.join(FIXTURES, "update-feed.xml")) as kept:
            self.assertEqual(generated.read(), kept.read())

    def test_the_tool_starts_no_process(self) -> None:
        """The key is a file argument: nothing here may ask `security` or any other program."""
        with open(release_feed.__file__) as handle:
            source = handle.read()
        for forbidden in ("subprocess", "os.system", "os.popen", "Keychain"):
            self.assertNotIn(forbidden, source.replace("never reads the Keychain", ""))


if __name__ == "__main__":
    unittest.main()
