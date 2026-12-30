"""The Help book build: every walkthrough key reaches a page and an indexed anchor.

`tools/help_book.py` is run against fixture documents and against the repository's own, into a
temp directory, with hiutil answered by a scripted runner: it writes an index file where `-f`
points and lists back the anchors it finds in the pages, as `hiutil -F` does, so the generator's
own check that the index includes every key is exercised without spawning anything. Every source
document, the Help book's own pages in docs/help/ included, is required, and every relative link and
image in the built book must name a file and anchor it contains, with every page reachable from the
front. An image comes from docs/help/images, here tests/fixtures/help-images, and no other place.
"""

import os
import plistlib
import re
import subprocess
import sys
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Set

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import help_book  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPOSITORY_IMAGES = os.path.join(ROOT, help_book.IMAGE_FOLDER)
FIXTURE_IMAGES = os.path.join(ROOT, "tests", "fixtures", "help-images")
TASKS = """# Tasks

## Tasks

Every row names one of these by its **Walkthrough key**, which is not a key line.

### 1. Refresh things

- **Trigger:** something old.
- **Walkthrough key:** `refresh-things`
- **Walkthrough:**

  1. Run the row's command:

     ```bash
     <command>
     ```

  2. Press **Re-check This**.

### 2. Remove [a copy](decisions.md) of `tool`

| Field | Value |
| --- | --- |
| verdict | `confirm` |

- **Walkthrough key:** `remove-copy`

#### A subsection that stays in the page

Text under it, and a [link](work-mac.md#settings).

### 3. Not a walkthrough

No key here.
"""
WORK_MAC = "# On computers you don't own\n\nWhat it leaves alone.\n\n## Settings\n\n- one\n"
FRONT_PAGE = (
    "# Downtimer Help\n\nIt answers one question.\n\n## Where to go next\n\n"
    "- [The three lights](lights.md#the-apple-light)\n- [Managed Macs](../work-mac.md)\n"
)
LIGHTS = "# The three lights\n\nThree squares.\n\n## The Apple light\n\nmacOS.\n"
ANCHOR = re.compile(r'<a name="([^"]+)"')
HREF = re.compile(r'(?:href|src)="([^"]+)"')
TARGET_ID = '(?:id|name)="{}"'


class ScriptedHiutil:
    """Answers the two hiutil forms the generator runs and refuses anything else."""

    def __init__(self, drop_anchor: str = "", write_index: bool = True) -> None:
        self.drop_anchor = drop_anchor
        self.write_index = write_index
        self.calls: List[List[str]] = []
        self.indexed = ""

    def __call__(self, argv: List[str], **_: Any) -> "subprocess.CompletedProcess[str]":
        self.calls.append(argv)
        if argv[0] != help_book.HIUTIL:
            raise AssertionError("unexpected program {}".format(argv))
        output = argv[argv.index("-f") + 1]
        if "-C" in argv:
            self.indexed = argv[-1]
            if self.write_index:
                with open(output, "w") as handle:
                    handle.write("index of {}\n".format(argv[-1]))
            return subprocess.CompletedProcess(argv, 0, "", "")
        if "-F" in argv:
            return subprocess.CompletedProcess(argv, 0, self.listing(), "")
        raise AssertionError("unexpected hiutil arguments {}".format(argv))

    def listing(self) -> str:
        """`/<page>#<anchor>` per anchor in the indexed pages, as `hiutil -F` prints them."""
        lines: List[str] = []
        for directory, _, names in os.walk(self.indexed):
            for name in names:
                if not name.endswith(".html"):
                    continue
                path = os.path.join(directory, name)
                with open(path) as handle:
                    anchors = ANCHOR.findall(handle.read())
                page = "/" + os.path.relpath(path, self.indexed)
                lines.extend(
                    "{}#{}".format(page, anchor) for anchor in anchors if anchor != self.drop_anchor
                )
        return "\n".join(lines) + "\n"


def fixture_sources(tasks: str = TASKS) -> Dict[str, str]:
    return {
        help_book.TASKS_DOCUMENT: tasks,
        help_book.WORK_MAC_DOCUMENT: WORK_MAC,
        help_book.FRONT_PAGE_DOCUMENT: FRONT_PAGE,
        help_book.LIGHTS_DOCUMENT: LIGHTS,
    }


def unresolved_links(localized: str) -> List[str]:
    """`page -> href` for every relative link in the book that names no file in it, or an anchor
    its target page lacks, plus every page no chain of links from the front page reaches."""
    problems: List[str] = []
    links: Dict[str, Set[str]] = {}
    for directory, _, names in os.walk(localized):
        for name in names:
            if not name.endswith(".html"):
                continue
            page = os.path.relpath(os.path.join(directory, name), localized)
            links[page] = set()
            with open(os.path.join(localized, page)) as handle:
                body = handle.read()
            for href in HREF.findall(body):
                if re.match(r"^(https?|mailto):", href):
                    continue
                path, _, fragment = href.partition("#")
                target = page
                if path:
                    target = os.path.normpath(os.path.join(os.path.dirname(page), path))
                if not os.path.isfile(os.path.join(localized, target)):
                    problems.append("{} -> {}".format(page, href))
                    continue
                links[page].add(target)
                if fragment:
                    with open(os.path.join(localized, target)) as handle:
                        if not re.search(TARGET_ID.format(re.escape(fragment)), handle.read()):
                            problems.append("{} -> {} (no such anchor)".format(page, href))
    reached = {help_book.ACCESS_PAGE}
    frontier = [help_book.ACCESS_PAGE]
    while frontier:
        page = frontier.pop()
        for target in links.get(page, set()) - reached:
            reached.add(target)
            frontier.append(target)
    # A generator of the pages no link chain from the front page reaches.
    problems.extend("unreachable: " + page for page in sorted(set(links) - reached))
    return problems


class HelpBookFromFixtures(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory(prefix="help-book-test-")
        self.output = os.path.join(self.scratch.name, "Downtimer.help")
        self.localized = os.path.join(self.output, "Contents", "Resources", help_book.LOCALIZATION)

    def tearDown(self) -> None:
        self.scratch.cleanup()

    def build(self, runner: Optional[ScriptedHiutil] = None, tasks: str = TASKS) -> List[str]:
        runner = runner or ScriptedHiutil()
        return help_book.build_book(fixture_sources(tasks), self.output, "7", runner)

    def read(self, relative: str) -> str:
        with open(os.path.join(self.localized, relative)) as handle:
            return handle.read()

    def test_the_bundle_is_shaped_as_help_viewer_reads_it(self) -> None:
        self.build()
        with open(os.path.join(self.output, "Contents", "Info.plist"), "rb") as handle:
            info = plistlib.load(handle)
        self.assertEqual(info["CFBundleIdentifier"], help_book.BOOK_IDENTIFIER)
        self.assertEqual(info["HPDBookTitle"], help_book.BOOK_TITLE)
        self.assertEqual(info["CFBundleVersion"], "7")
        for key in ("HPDBookAccessPath", "HPDBookIndexPath", "HPDBookCSIndexPath"):
            self.assertTrue(os.path.isfile(os.path.join(self.localized, info[key])), key)
        self.assertIn('name="AppleTitle"', self.read(info["HPDBookAccessPath"]))
        self.assertFalse(os.path.exists(self.output + ".partial"))

    def test_every_key_has_a_page_with_its_anchor_and_a_front_page_link(self) -> None:
        keys = self.build()
        self.assertEqual(keys, ["refresh-things", "remove-copy"])
        front = self.read(help_book.ACCESS_PAGE)
        for key in keys:
            page = "{}/{}.html".format(help_book.WALKTHROUGH_DIRECTORY, key)
            self.assertIn('<a name="{0}" id="{0}">'.format(key), self.read(page))
            self.assertIn('href="{}"'.format(page), front)
        self.assertIn("It answers one question.", front)

    def test_the_front_page_and_the_lights_page_come_from_their_sources(self) -> None:
        self.build()
        front = self.read(help_book.ACCESS_PAGE)
        lights = self.read(help_book.LIGHTS_PAGE)
        # The front page is its source rendered whole, then the generated walkthrough list.
        self.assertLess(front.index("Where to go next"), front.index("Walkthroughs"))
        self.assertIn('href="{}#the-apple-light"'.format(help_book.LIGHTS_PAGE), front)
        self.assertIn('href="{}"'.format(help_book.WORK_MAC_PAGE), front)
        self.assertIn("<title>The three lights</title>", lights)
        self.assertIn('<h2 id="the-apple-light">The Apple light</h2>', lights)
        self.assertIn('href="{}"'.format(help_book.ACCESS_PAGE), lights)

    def test_every_link_resolves_and_every_page_is_reachable(self) -> None:
        self.build()
        self.assertEqual(unresolved_links(self.localized), [])

    def test_the_link_check_sees_a_dead_link_and_an_orphan(self) -> None:
        self.build()
        with open(os.path.join(self.localized, "orphan.html"), "w") as handle:
            handle.write(
                '<a href="missing.html">x</a> <a href="lights.html#nowhere">y</a>'
                ' <img src="images/gone.png" alt="">'
            )
        self.assertEqual(
            unresolved_links(self.localized),
            [
                "orphan.html -> missing.html",
                "orphan.html -> lights.html#nowhere (no such anchor)",
                "orphan.html -> images/gone.png",
                "unreachable: orphan.html",
            ],
        )

    def test_every_page_has_the_band_and_the_stylesheet_both_appearances(self) -> None:
        self.build()
        self.assertIn("<header>Downtimer Help</header>\n<main>", self.read(help_book.ACCESS_PAGE))
        self.assertIn(
            '<header><a href="../index.html">Downtimer Help</a></header>',
            self.read("walkthroughs/remove-copy.html"),
        )
        style = self.read(help_book.STYLESHEET)
        self.assertIn("@media (prefers-color-scheme: dark)", style)
        # Nothing the book loads may come from the network: Help Viewer may be offline.
        self.assertNotRegex(style, r"url\(|@import|https?:")

    def test_an_image_in_the_help_folder_is_copied_beside_the_pages(self) -> None:
        sources = fixture_sources(
            TASKS.replace("2. Press", "2. Look: ![The row](help/images/square.png)\n\n  3. Press")
        )
        sources[help_book.FRONT_PAGE_DOCUMENT] += "\n![The three squares](images/square.png)\n"
        help_book.build_book(sources, self.output, "7", ScriptedHiutil(), FIXTURE_IMAGES)
        with open(os.path.join(FIXTURE_IMAGES, "square.png"), "rb") as handle:
            expected = handle.read()
        with open(os.path.join(self.localized, "images", "square.png"), "rb") as handle:
            self.assertEqual(handle.read(), expected)
        self.assertIn(
            '<img src="images/square.png" alt="The three squares" loading="lazy">',
            self.read(help_book.ACCESS_PAGE),
        )
        self.assertIn('src="../images/square.png"', self.read("walkthroughs/refresh-things.html"))
        self.assertEqual(unresolved_links(self.localized), [])

    def test_an_image_from_anywhere_else_fails_the_build(self) -> None:
        for source in (
            "https://example.com/square.png",
            "/tmp/square.png",
            "images/absent.png",
            "../../tests/fixtures/help-images/square.png",
            "images/notes.txt",
        ):
            with self.subTest(source=source):
                sources = fixture_sources()
                sources[help_book.LIGHTS_DOCUMENT] += "\n![A light]({})\n".format(source)
                runner = ScriptedHiutil()
                with self.assertRaises(help_book.BookError) as raised:
                    help_book.build_book(sources, self.output, "7", runner, FIXTURE_IMAGES)
                self.assertEqual(raised.exception.code, help_book.EXIT_SOURCE)
                self.assertIn(help_book.LIGHTS_DOCUMENT, str(raised.exception))
                self.assertIn(source, str(raised.exception))
                self.assertFalse(os.path.exists(self.output))

    def test_every_source_document_is_required(self) -> None:
        for number, missing in enumerate(fixture_sources()):
            with self.subTest(missing=missing):
                root = os.path.join(self.scratch.name, "root-{}".format(number))
                for relative, text in fixture_sources().items():
                    if relative == missing:
                        continue
                    os.makedirs(os.path.dirname(os.path.join(root, relative)), exist_ok=True)
                    with open(os.path.join(root, relative), "w") as handle:
                        handle.write(text)
                with self.assertRaises(help_book.BookError) as raised:
                    help_book.read_sources(root)
                self.assertEqual(raised.exception.code, help_book.EXIT_SOURCE)
                self.assertIn(missing, str(raised.exception))

    def test_a_page_with_no_title_heading_is_refused(self) -> None:
        sources = fixture_sources()
        sources[help_book.LIGHTS_DOCUMENT] = "Three squares, and no heading.\n"
        with self.assertRaises(help_book.BookError) as raised:
            help_book.build_book(sources, self.output, "7", ScriptedHiutil())
        self.assertEqual(raised.exception.code, help_book.EXIT_SOURCE)
        self.assertIn(help_book.LIGHTS_DOCUMENT, str(raised.exception))
        self.assertFalse(os.path.exists(self.output))

    def test_a_walkthrough_page_is_its_section_and_no_more(self) -> None:
        self.build()
        page = self.read("walkthroughs/remove-copy.html")
        self.assertIn("A subsection that stays in the page", page)
        self.assertNotIn("Not a walkthrough", page)
        self.assertNotIn("Refresh things", page)
        # The heading became the page's <h1>, with the link to a file outside the book as text.
        self.assertIn("<h1", page)
        self.assertIn("Remove a copy of <code>tool</code>", page)
        self.assertIn('href="../work-mac.html#settings"', page)
        self.assertIn("<td><code>confirm</code></td>", page)

    def test_a_fenced_command_inside_a_step_stays_a_command(self) -> None:
        self.build()
        page = self.read("walkthroughs/refresh-things.html")
        # Inside the step it belongs to, not a block of its own after the list.
        self.assertIn(
            "<li><p>Run the row's command:</p>\n<pre><code>&lt;command&gt;</code></pre></li>", page
        )
        self.assertNotIn("```", page)
        self.assertIn("<strong>Re-check This</strong>", page)

    def test_every_index_is_built_with_anchors(self) -> None:
        runner = ScriptedHiutil()
        self.build(runner)
        builds = [call for call in runner.calls if "-C" in call]
        self.assertEqual(sorted(call[2] for call in builds), ["corespotlight", "lsm"])
        self.assertTrue(all("-a" in call for call in builds))

    def test_an_index_missing_an_anchor_fails_and_leaves_no_book(self) -> None:
        with self.assertRaises(help_book.BookError) as raised:
            self.build(ScriptedHiutil(drop_anchor="remove-copy"))
        self.assertEqual(raised.exception.code, help_book.EXIT_INDEX)
        self.assertIn("remove-copy", str(raised.exception))
        self.assertFalse(os.path.exists(self.output))

    def test_no_index_written_is_a_failure(self) -> None:
        with self.assertRaises(help_book.BookError) as raised:
            self.build(ScriptedHiutil(write_index=False))
        self.assertEqual(raised.exception.code, help_book.EXIT_INDEX)

    def test_a_repeated_key_is_refused(self) -> None:
        with self.assertRaises(help_book.BookError) as raised:
            self.build(tasks=TASKS.replace("`remove-copy`", "`refresh-things`"))
        self.assertEqual(raised.exception.code, help_book.EXIT_SOURCE)

    def test_another_bundle_at_the_output_is_left_alone(self) -> None:
        os.makedirs(os.path.join(self.output, "Contents"))
        with open(os.path.join(self.output, "Contents", "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleIdentifier": "com.example.other"}, handle)
        with self.assertRaises(help_book.BookError) as raised:
            self.build()
        self.assertEqual(raised.exception.code, help_book.EXIT_NOT_THIS_BOOK)
        self.assertEqual(os.listdir(os.path.join(self.output, "Contents")), ["Info.plist"])

    def test_a_rebuild_replaces_the_previous_book(self) -> None:
        self.build()
        self.build(tasks=TASKS.replace("`remove-copy`", "`remove-other-copy`"))
        self.assertEqual(
            sorted(os.listdir(os.path.join(self.localized, "walkthroughs"))),
            ["refresh-things.html", "remove-other-copy.html"],
        )


class HelpBookFromTheRepository(unittest.TestCase):
    def test_every_walkthrough_key_in_the_tasks_document_resolves(self) -> None:
        sources = help_book.read_sources(ROOT)
        # The key lines as test_walkthroughs reads them, so the book and the rows agree.
        expected = re.findall(
            r"^\s*- \*\*Walkthrough key:\*\* `([a-z0-9-]+)`\s*$",
            sources[help_book.TASKS_DOCUMENT],
            re.M,
        )
        with tempfile.TemporaryDirectory(prefix="help-book-repo-") as scratch:
            output = os.path.join(scratch, "Downtimer.help")
            keys = help_book.build_book(sources, output, "1", ScriptedHiutil(), REPOSITORY_IMAGES)
            localized = os.path.join(output, "Contents", "Resources", help_book.LOCALIZATION)
            for key in expected:
                with open(os.path.join(localized, "walkthroughs", key + ".html")) as handle:
                    self.assertIn('<a name="{}"'.format(key), handle.read())
        self.assertEqual(keys, expected)

    def test_the_help_pages_are_sources_and_every_page_resolves(self) -> None:
        # The book's own pages are required by name, so dropping one from the generator fails.
        pages = dict(help_book.DOCUMENT_PAGES)
        self.assertEqual(pages.get(os.path.join("docs", "help", "front-page.md")), "index.html")
        self.assertEqual(pages.get(os.path.join("docs", "help", "lights.md")), "lights.html")
        self.assertEqual(pages.get(os.path.join("docs", "work-mac.md")), "work-mac.html")
        sources = help_book.read_sources(ROOT)
        with tempfile.TemporaryDirectory(prefix="help-book-repo-") as scratch:
            output = os.path.join(scratch, "Downtimer.help")
            help_book.build_book(sources, output, "1", ScriptedHiutil(), REPOSITORY_IMAGES)
            localized = os.path.join(output, "Contents", "Resources", help_book.LOCALIZATION)
            for page in ("index.html", "lights.html", "work-mac.html"):
                self.assertTrue(os.path.isfile(os.path.join(localized, page)), page)
            self.assertEqual(unresolved_links(localized), [])

    # "the orange square", "the light turns red": a state named by a hue the palette can change.
    # Naming the palette's own colors, as in "orange is the default", is not that.
    STATE_BY_COLOR = re.compile(
        r"\b(?:red|green|orange|blue|amber|yellow) (?:square|light|mark|icon|state)s?\b"
        r"|\b(?:square|light|mark|icon)s? (?:is|are|turns?|goes|shows?|becomes?|stays?) "
        r"(?:red|green|orange|blue|amber|yellow)\b"
    )

    def test_the_lights_page_names_no_state_by_color(self) -> None:
        # The palette is configurable, so a state is failing, passing or not known, never a hue.
        for named in ("an orange square", "the light turns red", "both squares are green"):
            self.assertIsNotNone(self.STATE_BY_COLOR.search(named), named)
        self.assertIsNone(self.STATE_BY_COLOR.search("orange is the default"))
        with open(os.path.join(ROOT, help_book.LIGHTS_DOCUMENT)) as handle:
            lights = handle.read().lower()
        self.assertIsNone(self.STATE_BY_COLOR.search(lights))
        for light in ("## the apple light", "## the git light", "## the third-party light"):
            self.assertIn(light, lights)

    def test_the_popover_link_opens_the_page_and_anchor_the_generator_writes(self) -> None:
        # The walkthrough popover's *Open in Help* opens `HelpBook.bookName` at the key as anchor,
        # on `<walkthroughDirectory>/<key>.html`; the generator writes exactly that page with that
        # anchor, so the two are held to one contract from both sides.
        with open(os.path.join(ROOT, "app", "Sources", "Downtimer", "HelpBook.swift")) as handle:
            swift = handle.read()
        # A dict comprehension of the file's `static let name = "value"` constants.
        constants = {
            found.group(1): found.group(2)
            for found in re.finditer(r'static let (\w+) = "([^"]*)"', swift)
        }
        self.assertEqual(constants.get("bookName"), help_book.BOOK_IDENTIFIER)
        self.assertEqual(constants.get("walkthroughDirectory"), help_book.WALKTHROUGH_DIRECTORY)
        self.assertIn(r'"\(walkthroughDirectory)/\($0).html#\($0)"', swift)
        sources = help_book.read_sources(ROOT)
        walkthroughs = help_book.walkthrough_sections(sources[help_book.TASKS_DOCUMENT])
        pages = help_book.book_pages(walkthroughs, sources, REPOSITORY_IMAGES)
        for key, _ in walkthroughs:
            page = "{}/{}.html".format(constants.get("walkthroughDirectory"), key)
            self.assertIn('id="{}"'.format(key), pages.get(page, ""), page)

    def test_the_app_names_the_book_the_generator_writes(self) -> None:
        with open(os.path.join(ROOT, "build.sh")) as handle:
            build = handle.read()
        self.assertTrue("tools/help_book.py" in build, "build.sh does not run the generator")
        # A dict comprehension of build.sh's top-level NAME="value" assignments.
        assigned = {
            found.group(1): found.group(2)
            for found in re.finditer(r'^([A-Z_]+)="([^"]*)"$', build, re.M)
        }
        identifier = assigned.get("HELP_BOOK_ID", "").replace(
            "${BUNDLE_ID}", assigned.get("BUNDLE_ID", "")
        )
        self.assertEqual(
            assigned.get("HELP_BOOK_FOLDER"), os.path.basename(help_book.DEFAULT_OUTPUT)
        )
        self.assertEqual(identifier, help_book.BOOK_IDENTIFIER)
        for key, variable in (
            ("CFBundleHelpBookFolder", "HELP_BOOK_FOLDER"),
            ("CFBundleHelpBookName", "HELP_BOOK_ID"),
        ):
            pattern = r"<key>{}</key>\s*<string>\$\{{{}\}}</string>".format(key, variable)
            self.assertTrue(re.search(pattern, build), "build.sh's Info.plist lacks " + key)


if __name__ == "__main__":
    unittest.main()
