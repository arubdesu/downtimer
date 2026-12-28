"""site/, the splash page at downtimer.jp.net, checked as files: no part of it is served here.

The page's download links are compared with what tools/release.sh prints for its Downtimer.pkg
and Downtimer.dmg uploads in a dry run against fakes (test_release_script's fixture), so the page
and the release cannot name different objects. Every page is parsed for scripts, inline styles,
external origins and local references, every page is regenerated from its source in docs/ (the
splash page from docs/landing.md), and the build's source fingerprint is shown to ignore site/ so
that editing the page never marks an installed build stale. The splash page's wording is checked
in index.html, which the regeneration test holds equal to what docs/landing.md renders to.
"""

import datetime
import html.parser
import os
import re
import shutil
import sys
import tempfile
import unittest
from typing import Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import cask_hints
import checks_apple
import dtconfig
import github_forks
import jetbrains_toolbox
import recipe_index
import self_updaters
import test_release_script

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
)
import site_pages  # noqa: E402  pylint: disable=wrong-import-position
import source_fingerprint  # noqa: E402  pylint: disable=wrong-import-position

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(REPO_ROOT, "site")
# The button, a person's download, and the line for AI agents and other automated clients.
DOWNLOAD_URL = "https://upd8s.downtimer.jp.net/Downtimer.pkg"
AGENT_DOWNLOAD_URL = "https://upd8s.downtimer.jp.net/Downtimer.dmg"
# The site's own host, which an absolute-URL rule in `_headers` names.
SITE_HOST = "downtimer.jp.net"
POLICY = "default-src 'self'; img-src 'self'; style-src 'self'"
# Attributes whose value is a URL the browser loads or navigates to.
URL_ATTRIBUTES = ("href", "src", "srcset", "action", "poster", "data", "formaction")
# Elements whose URL is loaded with the page rather than followed by a click.
LOADED = {
    ("img", "src"),
    ("img", "srcset"),
    ("link", "href"),
    ("script", "src"),
    ("source", "src"),
    ("source", "srcset"),
    ("iframe", "src"),
    ("object", "data"),
}
EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//)", re.I)


class Page(html.parser.HTMLParser):
    """Every tag, every URL with its tag and attribute, and every id, of one HTML file."""

    def __init__(self, path: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: List[Tuple[str, Dict[str, Optional[str]]]] = []
        self.urls: List[Tuple[str, str, str]] = []
        self.ids: Set[str] = set()
        with open(path) as handle:
            self.feed(handle.read())

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attributes = dict(attrs)
        self.tags.append((tag, attributes))
        for name, value in attributes.items():
            if name in URL_ATTRIBUTES and value is not None:
                self.urls.append((tag, name, value))
        if attributes.get("id"):
            self.ids.add(str(attributes["id"]))


def site_pages_on_disk() -> List[str]:
    return sorted(name for name in os.listdir(SITE) if name.endswith(".html"))


class TheDownloadIsWhatTheReleaseUploads(test_release_script.ReleaseFixture):
    def test_the_page_links_the_urls_release_sh_uploads_as_downtimer_pkg_and_dmg(self) -> None:
        # Empty, so release.sh falls back to its own defaults: the nightly bucket and domain.
        status, output = self.run_release("--dry-run", RELEASE_DOMAIN="", RELEASE_BUCKET="")
        self.assertEqual(status, 0, output)
        alias = re.findall(
            r"^\S*wrangler r2 object put \S+/(Downtimer\.(?:dmg|pkg)) ", output, re.M
        )
        self.assertEqual(alias, ["Downtimer.dmg", "Downtimer.pkg"], output)
        newest = re.findall(r"^  newest +(\S+)$", output, re.M)
        self.assertEqual(newest, [AGENT_DOWNLOAD_URL, DOWNLOAD_URL], output)
        page = Page(os.path.join(SITE, "index.html"))
        buttons = [
            attributes.get("href")
            for tag, attributes in page.tags
            if tag == "a" and attributes.get("class") == "button"
        ]
        self.assertEqual(buttons, [DOWNLOAD_URL])
        disk_images = [url for tag, name, url in page.urls if url.endswith(".dmg")]
        self.assertEqual(disk_images, [AGENT_DOWNLOAD_URL])

    def test_the_page_sends_agents_to_the_disk_image(self) -> None:
        with open(os.path.join(SITE, "index.html")) as handle:
            text = handle.read()
        line = re.search(r"<li>AI agents and other automated clients:.*?</li>", text, re.S)
        assert line is not None, "the page has no line for AI agents"
        self.assertIn('href="{}"'.format(AGENT_DOWNLOAD_URL), line.group(0))


# The security policy, which the splash page's footer and security.txt both name.
SECURITY_POLICY = "https://github.com/arubdesu/downtimer/blob/main/SECURITY.md"
# The page's only other links: the public source, its author and its security policy. Links,
# never loads.
SOURCE_LINKS = {
    "https://github.com/arubdesu/downtimer",
    "https://github.com/arubdesu",
    SECURITY_POLICY,
    # Where testers send feedback: issues, or the MacAdmins Slack.
    "https://github.com/arubdesu/downtimer/issues",
    "https://www.macadmins.org",
    # The macOS release feed the Apple light compares against, named in the privacy section.
    "https://sofa.macadmins.io",
}
SECURITY_TXT = os.path.join(SITE, ".well-known", "security.txt")
GETTING_STARTED = os.path.join(REPO_ROOT, "docs", "getting-started.md")
PRIVACY_HEADING = "## What Downtimer reads, stores and sends"
PRIVACY_ANCHOR = "getting-started.html#what-downtimer-reads-stores-and-sends"


class ThePagesLoadNothingFromElsewhere(unittest.TestCase):
    def test_the_splash_page_links_out_only_to_the_download_the_source_and_feedback(self) -> None:
        page = Page(os.path.join(SITE, "index.html"))
        external = [url for tag, name, url in page.urls if EXTERNAL.match(url)]
        self.assertIn(DOWNLOAD_URL, external)
        self.assertIn(AGENT_DOWNLOAD_URL, external)
        downloads = {DOWNLOAD_URL, AGENT_DOWNLOAD_URL}
        self.assertEqual(sorted(set(external) - downloads), sorted(SOURCE_LINKS))

    def test_no_page_loads_anything_from_another_origin(self) -> None:
        # A rendered guide may link out, as its source does, but loads only its own files.
        for name in site_pages_on_disk():
            with self.subTest(page=name):
                page = Page(os.path.join(SITE, name))
                loaded = [
                    url
                    for tag, attribute, url in page.urls
                    if (tag, attribute) in LOADED and EXTERNAL.match(url)
                ]
                self.assertEqual(loaded, [])

    def test_no_page_has_a_script_an_inline_style_or_a_handler(self) -> None:
        for name in site_pages_on_disk():
            with self.subTest(page=name):
                page = Page(os.path.join(SITE, name))
                tags = [tag for tag, attributes in page.tags]
                self.assertNotIn("script", tags)
                self.assertNotIn("style", tags)
                inline = [
                    (tag, attribute)
                    for tag, attributes in page.tags
                    for attribute in attributes
                    if attribute == "style" or attribute.startswith("on")
                ]
                self.assertEqual(inline, [])
                policies = [
                    attributes.get("content")
                    for tag, attributes in page.tags
                    if tag == "meta"
                    and (attributes.get("http-equiv") or "").lower() == "content-security-policy"
                ]
                self.assertEqual(policies, [POLICY])

    def test_the_stylesheet_imports_and_loads_nothing(self) -> None:
        with open(os.path.join(SITE, "style.css")) as handle:
            css = handle.read()
        self.assertNotIn("@import", css)
        self.assertNotIn("url(", css)
        self.assertNotIn("@font-face", css)


class TheSplashPageSaysItWasWrittenByAI(unittest.TestCase):
    """The disclosure is the first thing in <main>, so it shows above the fold before the
    download button, and names what a person made rather than AI."""

    def test_the_disclosure_is_there_and_comes_before_the_download_button(self) -> None:
        page = Page(os.path.join(SITE, "index.html"))
        tags = page.tags
        notes = [
            index
            for index, (tag, attributes) in enumerate(tags)
            if tag == "aside" and attributes.get("class") == "disclosure"
        ]
        buttons = [
            index
            for index, (tag, attributes) in enumerate(tags)
            if tag == "a" and attributes.get("href") == DOWNLOAD_URL
        ]
        self.assertEqual(len(notes), 1, "the page has no AI disclosure, or more than one")
        self.assertEqual(len(buttons), 1)
        self.assertLess(notes[0], buttons[0], "the AI disclosure comes after the download")
        self.assertEqual(tags[notes[0]][1].get("role"), "note")
        with open(os.path.join(SITE, "index.html")) as handle:
            found = re.search(r'<aside class="disclosure".*?</aside>', handle.read(), re.S)
        assert found is not None
        # The heading says what was made by AI, so "Code reviewed by AI" is not enough.
        heading = re.search(r'<strong id="disclosure-heading">(.*?)</strong>', found.group(0), re.S)
        assert heading is not None, "the disclosure has no heading"
        # Exactly, so "Not Coded by AI" or "Partly Coded by AI" fails.
        self.assertEqual(" ".join(heading.group(1).split()), "WARNING: Coded by AI.")
        # The body, without the heading, must say it again in its own words, so the heading
        # alone cannot satisfy the checks below.
        body = re.sub(r"<[^>]+>", "", found.group(0).replace(heading.group(0), ""))
        sentences = re.split(r"(?<=[.!?])\s+", " ".join(body.split()))
        # The exceptions are pinned whole, so a person's part cannot grow by a rewrite.
        self.assertIn(
            "The exceptions are the app icon (by the wife) and every design and QA decision,"
            " which a human person made",
            " ".join(sentences),
        )
        # One sentence says the code was made by AI: the word "code", a verb of making before
        # "by AI" or "by clankers", and no negation. So a repeated heading ("Coded by AI"),
        # "its code was not written by AI", "reviewed by clankers" alone or "This app, but not
        # its code" each fail.
        affirmative = [
            sentence
            for sentence in sentences
            if re.search(r"\bcode\b", sentence, re.I)
            and re.search(r"\b(done|written|made)\b( and reviewed)? by (AI|clankers)\b", sentence)
            and not re.search(r"\b(not|no|never)\b|n't\b", sentence, re.I)
        ]
        self.assertEqual(
            len(affirmative), 1, "no sentence of the disclosure says the app's code was made by AI"
        )


class TheLocalReferencesResolve(unittest.TestCase):
    def test_every_local_file_and_anchor_a_page_names_is_there(self) -> None:
        for name in site_pages_on_disk():
            page = Page(os.path.join(SITE, name))
            for _tag, _attribute, url in page.urls:
                if EXTERNAL.match(url):
                    continue
                with self.subTest(page=name, url=url):
                    path, _, fragment = url.partition("#")
                    target = os.path.join(SITE, path) if path else os.path.join(SITE, name)
                    self.assertTrue(os.path.isfile(target), target)
                    if fragment:
                        self.assertIn(fragment, Page(target).ids)

    def test_the_icon_is_a_png_of_256_or_512_pixels(self) -> None:
        with open(os.path.join(SITE, "icon.png"), "rb") as handle:
            header = handle.read(24)
        self.assertEqual(header[:8], b"\x89PNG\r\n\x1a\n")
        width, height = int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")
        self.assertIn((width, height), {(256, 256), (512, 512)})
        page = Page(os.path.join(SITE, "index.html"))
        images = [attributes for tag, attributes in page.tags if tag == "img"]
        self.assertTrue(images)
        for attributes in images:
            self.assertTrue((attributes.get("alt") or "").strip(), attributes)


class TheIconsMatchTheColorScheme(unittest.TestCase):
    """The hero shows Icon Composer's dark render in dark mode, and every page names a favicon for
    each scheme, one with no `media` for a browser that ignores it, and Apple's touch icon."""

    def test_the_hero_icon_has_a_dark_source_of_the_same_size(self) -> None:
        page = Page(os.path.join(SITE, "index.html"))
        tags = [tag for tag, attributes in page.tags]
        self.assertIn("picture", tags)
        sources = [attributes for tag, attributes in page.tags if tag == "source"]
        self.assertEqual(
            sources, [{"srcset": "icon-dark.png", "media": "(prefers-color-scheme: dark)"}]
        )
        # The <img> after the <source>, the fallback a browser in light mode shows.
        fallback = page.tags[tags.index("source") + 1]
        self.assertEqual(fallback[0], "img")
        self.assertEqual(fallback[1].get("src"), "icon.png")
        self.assertEqual(fallback[1].get("width"), fallback[1].get("height"))
        light = site_pages.image_size(os.path.join(SITE, "icon.png"))
        self.assertEqual(site_pages.image_size(os.path.join(SITE, "icon-dark.png")), light)

    def test_every_page_names_a_favicon_for_each_scheme_and_a_touch_icon(self) -> None:
        for name in site_pages_on_disk():
            with self.subTest(page=name):
                page = Page(os.path.join(SITE, name))
                links = [attributes for tag, attributes in page.tags if tag == "link"]
                icons = {
                    (attributes.get("href"), attributes.get("media"))
                    for attributes in links
                    if attributes.get("rel") == "icon"
                }
                self.assertEqual(
                    icons,
                    {
                        ("favicon.png", None),
                        ("favicon.png", "(prefers-color-scheme: light)"),
                        ("favicon-dark.png", "(prefers-color-scheme: dark)"),
                    },
                )
                touch = [
                    attributes.get("href")
                    for attributes in links
                    if attributes.get("rel") == "apple-touch-icon"
                ]
                self.assertEqual(touch, ["apple-touch-icon.png"])

    def test_each_icon_is_a_png_of_the_size_its_link_names(self) -> None:
        for name in site_pages_on_disk():
            page = Page(os.path.join(SITE, name))
            for tag, attributes in page.tags:
                if tag != "link" or attributes.get("rel") not in ("icon", "apple-touch-icon"):
                    continue
                with self.subTest(page=name, href=attributes.get("href")):
                    path = os.path.join(SITE, str(attributes.get("href")))
                    with open(path, "rb") as handle:
                        self.assertEqual(handle.read(8), site_pages.PNG_SIGNATURE)
                    width, height = site_pages.image_size(path)
                    self.assertEqual(attributes.get("sizes"), "{}x{}".format(width, height))

    def test_favicon_ico_is_an_icon_file(self) -> None:
        # A browser asks for /favicon.ico whatever the page names; the ICO header is 0, 1.
        with open(os.path.join(SITE, "favicon.ico"), "rb") as handle:
            self.assertEqual(handle.read(4), b"\x00\x00\x01\x00")


class TheRenderedPagesMatchTheirSources(unittest.TestCase):
    def test_every_rendered_page_is_what_its_source_renders_to(self) -> None:
        pages = site_pages.render_pages(REPO_ROOT)
        self.assertEqual(site_pages.stale_pages(REPO_ROOT, pages), [])
        # Every page in site/ is rendered, the splash page included, so none is edited by hand.
        rendered = sorted(os.path.basename(page) for page in pages)
        self.assertEqual(site_pages_on_disk(), rendered)

    def test_the_splash_page_keeps_its_section_ids(self) -> None:
        # The guide and outside links name these, such as index.html#updates, so a heading's
        # rewording in docs/landing.md must not move one.
        page = Page(os.path.join(SITE, "index.html"))
        sections = [attributes.get("id") for tag, attributes in page.tags if tag == "section"]
        self.assertEqual(
            sections,
            [
                "download",
                "what-it-does",
                "never",
                "before-you-install",
                "updates",
                "privacy",
                "source",
                "feedback",
            ],
        )

    def test_the_download_button_and_the_facts_keep_their_classes(self) -> None:
        page = Page(os.path.join(SITE, "index.html"))
        classes = [(tag, attributes.get("class")) for tag, attributes in page.tags]
        self.assertIn(("a", "button"), classes)
        self.assertIn(("ul", "facts"), classes)
        with open(os.path.join(SITE, "index.html")) as handle:
            self.assertNotIn("{.", handle.read())

    def test_a_landing_section_without_an_id_is_refused(self) -> None:
        directory = tempfile.mkdtemp(prefix="site-landing-test.")
        self.addCleanup(shutil.rmtree, directory)
        shutil.copytree(os.path.join(REPO_ROOT, "docs"), os.path.join(directory, "docs"))
        landing = os.path.join(directory, site_pages.LANDING_DOCUMENT)
        with open(landing) as handle:
            text = handle.read()
        with open(landing, "w") as handle:
            handle.write(text.replace("## Updates {#updates}", "## Updates"))
        with self.assertRaisesRegex(site_pages.SourceError, "has no"):
            site_pages.render_pages(directory)


# The smallest PNG header image_size reads, and a JPEG's start, an APP0 segment and a frame header.
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + (3).to_bytes(4, "big") + (2).to_bytes(4, "big")
)
TINY_JPEG = b"\xff\xd8" + b"\xff\xe0\x00\x04ab" + b"\xff\xc0\x00\x11\x08\x00\x05\x00\x07\x03"


class TheImagesRender(unittest.TestCase):
    def test_an_image_is_an_img_with_its_alt_and_source_escaped(self) -> None:
        rendered = site_pages.help_book.inline('see ![a "b" <c> **d**](shots/x&y.png) here', {})
        self.assertEqual(
            rendered,
            'see <img src="shots/x&amp;y.png" alt="a &quot;b&quot; &lt;c&gt; **d**" '
            'loading="lazy"> here',
        )

    def test_a_link_beside_an_image_stays_a_link(self) -> None:
        rendered = site_pages.help_book.inline("![a](x.png) [b](https://example.com)", {})
        self.assertIn('<a href="https://example.com">b</a>', rendered)
        self.assertNotIn("!", rendered)

    def test_the_help_book_points_the_same_image_at_its_own_copy(self) -> None:
        # One renderer for both: the site sizes the <img>, the book repoints it at images/.
        body = site_pages.help_book.render_markdown("text\n\n![a](images/square.png)", {}, 0)
        folder = os.path.join(REPO_ROOT, "tests", "fixtures", "help-images")
        document = os.path.join("docs", "help", "lights.md")
        self.assertEqual(
            site_pages.help_book.book_images(body, document, "../", folder),
            '<p>text</p>\n<p><img src="../images/square.png" alt="a" loading="lazy"></p>',
        )

    def test_a_png_and_a_jpeg_get_their_size_and_a_path_from_site(self) -> None:
        directory = tempfile.mkdtemp(prefix="site-image-test.")
        self.addCleanup(shutil.rmtree, directory)
        os.makedirs(os.path.join(directory, "site", "shots"))
        for name, data in (("a.png", TINY_PNG), ("b.jpg", TINY_JPEG)):
            with open(os.path.join(directory, "site", "shots", name), "wb") as handle:
                handle.write(data)
        body = site_pages.help_book.inline("![A](../site/shots/a.png) ![B](shots/b.jpg)", {})
        self.assertEqual(
            site_pages.sized_images(body, directory, "doc.md"),
            '<img src="shots/a.png" alt="A" width="3" height="2" loading="lazy"> '
            '<img src="shots/b.jpg" alt="B" width="7" height="5" loading="lazy">',
        )
        for source in ("shots/missing.png", "https://example.com/a.png", "/shots/a.png"):
            with self.subTest(source=source):
                body = site_pages.help_book.inline("![A]({})".format(source), {})
                with self.assertRaisesRegex(site_pages.SourceError, "not a file in site/"):
                    site_pages.sized_images(body, directory, "doc.md")

    def test_every_image_on_a_page_is_a_local_file_of_the_size_it_names(self) -> None:
        for name in site_pages_on_disk():
            page = Page(os.path.join(SITE, name))
            for tag, attributes in page.tags:
                if tag != "img":
                    continue
                with self.subTest(page=name, src=attributes.get("src")):
                    source = str(attributes.get("src") or "")
                    self.assertFalse(EXTERNAL.match(source) or source.startswith("/"), source)
                    path = os.path.join(SITE, source)
                    self.assertTrue(os.path.isfile(path), path)
                    self.assertTrue((attributes.get("alt") or "").strip(), attributes)
                    if attributes.get("loading") != "lazy":
                        continue  # the splash page's icon, which test_the_icon_is_a_png sizes
                    width, height = site_pages.image_size(path)
                    self.assertEqual(
                        (attributes.get("width"), attributes.get("height")),
                        (str(width), str(height)),
                    )


class TheColorsContrast(unittest.TestCase):
    """Every text color against what it is drawn on, in both schemes, at WCAG's 7:1 (AAA)."""

    PAIRS = (
        ("text", "background"),
        ("muted", "background"),
        ("accent", "background"),
        ("button-text", "accent"),
        ("text", "code-background"),
        ("text", "note-background"),
        # Links sit inside notes, and a link's code inside a note or a code span.
        ("accent", "code-background"),
        ("accent", "note-background"),
        ("muted", "code-background"),
    )

    def test_each_scheme_reaches_seven_to_one(self) -> None:
        with open(os.path.join(SITE, "style.css")) as handle:
            css = handle.read()
        light = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", css.split("@media")[0]))
        dark = dict(re.findall(r"--([a-z-]+): (#[0-9a-f]{6});", css.split("@media")[1]))
        for scheme, colors in (("light", light), ("dark", dark)):
            for foreground, background in self.PAIRS:
                with self.subTest(scheme=scheme, foreground=foreground):
                    ratio = contrast(colors[foreground], colors[background])
                    self.assertGreaterEqual(ratio, 7.0, (colors[foreground], colors[background]))


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def luminance(color: str) -> float:
    # A list comprehension of the red, green and blue channels as fractions, linearized per sRGB.
    channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


class TheGuideFitsANarrowScreen(unittest.TestCase):
    """The rendered guide links style.css under `body.document`, and that stylesheet lets the
    guide's text and code spans break anywhere, so a long path or URL does not make a phone scroll
    sideways (measured 772 px wide on a 390 px screen without it). Table cells break a word only
    when it overflows, because `anywhere` lets a column shrink to one letter a line, and a table
    wider than the screen scrolls on its own. A code span in a cell breaks as the cell's words do,
    by a rule more specific than `.document code`, and `.nowrap-tail` keeps the punctuation after
    a code span on its line while the span's own text still wraps. It checks that the declarations
    are there, not that they win the cascade or that the page then fits: no browser runs here."""

    WRAPPED = (".document p", ".document li", ".document code")
    CELLS = (".document td", ".document th", ".document td code", ".document th code")

    def declared(self, declaration: str) -> Set[str]:
        """Each selector of a rule in style.css that has the declaration, comments removed."""
        with open(os.path.join(SITE, "style.css")) as handle:
            css = re.sub(r"/\*.*?\*/", "", handle.read(), flags=re.S)
        found: Set[str] = set()
        pattern = r"(^|;)\s*{}\s*(;|$)".format(declaration)
        for selectors, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
            if re.search(pattern, body.strip()):
                found.update(" ".join(selector.split()) for selector in selectors.split(","))
        return found

    def test_the_guide_text_breaks_anywhere(self) -> None:
        with open(os.path.join(SITE, "getting-started.html")) as handle:
            page = handle.read()
        self.assertIn('<link rel="stylesheet" href="style.css">', page)
        self.assertIn('<body class="document">', page)
        wrapped = self.declared(r"overflow-wrap:\s*anywhere")
        for selector in self.WRAPPED:
            with self.subTest(selector=selector):
                self.assertIn(selector, wrapped)

    def test_no_table_cell_breaks_anywhere(self) -> None:
        # A selector whose last element is a td or th: `table td`, `.document th:first-child`.
        cell = re.compile(r"(^|[\s>+~])(td|th)(?![\w-])[^\s>+~]*$")
        for selector in sorted(self.declared(r"overflow-wrap:\s*anywhere")):
            with self.subTest(selector=selector):
                self.assertIsNone(cell.search(selector))
        wrapped = self.declared(r"overflow-wrap:\s*break-word")
        for selector in self.CELLS:
            with self.subTest(selector=selector):
                self.assertIn(selector, wrapped)
        self.assertIn(".document table", self.declared(r"overflow-x:\s*auto"))

    def test_punctuation_stays_with_its_code_span(self) -> None:
        self.assertIn(".nowrap-tail", self.declared(r"white-space:\s*nowrap"))
        self.assertIn(".nowrap-tail code", self.declared(r"white-space:\s*normal"))


class LongCodeSpansBreakBetweenParts(unittest.TestCase):
    """site_pages.breakable_code gives a long code span a <wbr> before each `.` and `/` and after
    each `_`, after escaping, and keeps punctuation after a span in a `.nowrap-tail` <span>. The
    Help book renders with help_book alone, so it gets neither."""

    def rendered(self, markdown: str) -> str:
        return site_pages.breakable_code(site_pages.help_book.inline(markdown, {}))

    def test_a_long_host_breaks_before_each_dot(self) -> None:
        self.assertEqual(
            self.rendered("`data.services.jetbrains.com`"),
            "<code>data<wbr>.services<wbr>.jetbrains<wbr>.com</code>",
        )

    def test_underscores_slashes_and_ends(self) -> None:
        self.assertEqual(
            self.rendered("`NVM_NODEJS_ORG_MIRROR` and `/usr/local/bin/` and `git version 2.`"),
            "<code>NVM_<wbr>NODEJS_<wbr>ORG_<wbr>MIRROR</code> and "
            "<code>/usr<wbr>/local<wbr>/bin/</code> and <code>git version 2.</code>",
        )

    def test_a_short_span_is_left_alone(self) -> None:
        self.assertEqual(self.rendered("`slack.com` a"), "<code>slack.com</code> a")

    def test_no_wbr_inside_an_entity_and_copied_text_is_unchanged(self) -> None:
        source = "a_b.c && \"d\" <e/f> 'g'"
        rendered = self.rendered("`{}`".format(source))
        self.assertNotRegex(rendered, r"&[#\w]*<wbr>")
        code = re.search(r"<code>(.*)</code>", rendered)
        assert code is not None
        self.assertEqual(html.unescape(code.group(1).replace("<wbr>", "")), source)

    def test_punctuation_after_a_span_stays_on_its_line(self) -> None:
        self.assertEqual(
            self.rendered("`slack.com`, `central.github.com`."),
            '<span class="nowrap-tail"><code>slack.com</code>,</span> '
            '<span class="nowrap-tail"><code>central<wbr>.github<wbr>.com</code>.</span>',
        )

    def test_a_pre_block_is_left_alone(self) -> None:
        body = "<pre><code>sudo installer -pkg x.pkg, -target /</code></pre>"
        self.assertEqual(site_pages.breakable_code(body), body)

    def test_the_help_book_gets_neither(self) -> None:
        with open(os.path.join(REPO_ROOT, "docs", "getting-started.md")) as handle:
            body = site_pages.help_book.render_markdown(handle.read(), {}, 0)
        self.assertNotIn("<wbr>", body)
        self.assertNotIn("nowrap-tail", body)
        with open(os.path.join(SITE, "getting-started.html")) as handle:
            page = handle.read()
        self.assertIn("<code>data<wbr>.services<wbr>.jetbrains<wbr>.com</code>", page)


class TheHeaders(unittest.TestCase):
    def rules(self) -> Dict[str, Dict[str, str]]:
        with open(os.path.join(SITE, "_headers")) as handle:
            lines = handle.read().splitlines()
        rules: Dict[str, Dict[str, str]] = {}
        current = ""
        for line in lines:
            if not line.strip() or line.startswith("#"):
                continue
            if not line[0].isspace():
                current = line.strip()
                self.assertNotIn(current, rules, "a path is listed twice")
                rules[current] = {}
                continue
            name, _, value = line.strip().partition(": ")
            # Header names are case-insensitive, and a name a rule sets twice, in any case, is
            # sent with both values joined, which a dict would collapse into one.
            self.assertNotIn(
                name.lower(),
                {each.lower() for each in rules[current]},
                "{} sets {} twice".format(current, name),
            )
            rules[current][name] = value
        return rules

    def declarations(self, path: str, header: str) -> List[Tuple[str, str]]:
        """(rule, value) for every rule that matches `path` and sets `header`, in any case.

        Pages joins the values of a header that two matching rules set, and applies the rules in
        file order, so a `! Name` line drops what the rules above it set. A rule may be a path or
        an absolute URL, a `*` matches anything and a `:name` placeholder one segment.
        """
        found: List[Tuple[str, str]] = []
        targets = (path, "https://" + SITE_HOST + path)
        for pattern, headers in self.rules().items():
            expression = re.sub(
                r":[A-Za-z_]+",
                "[^/]+",
                ".*".join(re.escape(part) for part in pattern.split("*")),
            )
            if not any(re.fullmatch(expression, target) for target in targets):
                continue
            if "! " + header in {name.lower() for name in headers}:
                found = []
            found.extend(
                (pattern, value) for name, value in headers.items() if name.lower() == header
            )
        return found

    def test_the_pages_are_cached_briefly_and_cache_control_is_set_once_per_path(self) -> None:
        rules = self.rules()
        self.assertNotIn("cache-control", {name.lower() for name in rules["/*"]})
        for path in ("/", "/index.html", "/getting-started", "/getting-started.html"):
            with self.subTest(path=path):
                declared = self.declarations(path, "cache-control")
                self.assertEqual([rule for rule, _ in declared], [path])
                found = re.search(r"max-age=(\d+)", declared[0][1])
                assert found is not None
                self.assertLessEqual(int(found.group(1)), 300)

    def test_every_path_gets_the_pages_policy_and_the_security_headers(self) -> None:
        every = self.rules()["/*"]
        self.assertTrue(every["Content-Security-Policy"].startswith(POLICY + ";"))
        self.assertIn("frame-ancestors 'none'", every["Content-Security-Policy"])
        self.assertEqual(every["X-Content-Type-Options"], "nosniff")
        self.assertEqual(every["Referrer-Policy"], "no-referrer")

    def test_only_the_link_preview_is_served_to_other_origins(self) -> None:
        # A chat app or social site loads the preview from its own origin, which same-origin CORP
        # refuses. Every other file keeps it.
        for path in ("/", "/index.html", "/icon.png", "/style.css"):
            with self.subTest(path=path):
                declared = self.declarations(path, "cross-origin-resource-policy")
                self.assertEqual(declared, [("/*", "same-origin")])
        preview = "/" + site_pages.SOCIAL_IMAGE
        declared = self.declarations(preview, "cross-origin-resource-policy")
        self.assertEqual(declared, [(preview, "cross-origin")])
        self.assertEqual(
            self.declarations(preview, "cache-control"), [(preview, "public, max-age=86400")]
        )


class TheSplashPageHasALinkPreview(unittest.TestCase):
    """The Open Graph and Twitter tags a chat app or social site reads to unfurl the URL."""

    def test_the_head_names_the_preview_by_its_absolute_url(self) -> None:
        page = Page(os.path.join(SITE, "index.html"))
        # A dict comprehension of each <meta>'s property or name and its content.
        meta = {
            str(attributes.get("property") or attributes.get("name")): str(
                attributes.get("content")
            )
            for tag, attributes in page.tags
            if tag == "meta" and (attributes.get("property") or attributes.get("name"))
        }
        self.assertEqual(meta["og:type"], "website")
        self.assertEqual(meta["og:site_name"], "Downtimer")
        self.assertEqual(meta["og:description"], meta["description"])
        self.assertTrue(meta["og:title"].startswith("Downtimer"))
        self.assertEqual(meta["og:url"], "https://" + SITE_HOST + "/")
        self.assertEqual(meta["twitter:card"], "summary_large_image")
        self.assertTrue(meta["og:image:alt"].strip())
        image = urlsplit(meta["og:image"])
        self.assertEqual((image.scheme, image.netloc), ("https", SITE_HOST))
        path = os.path.join(SITE, image.path.lstrip("/"))
        self.assertTrue(os.path.isfile(path), path)
        self.assertEqual(site_pages.image_size(path), (1200, 630))
        self.assertEqual((meta["og:image:width"], meta["og:image:height"]), ("1200", "630"))

    def test_the_preview_is_an_8_bit_png_with_no_alpha(self) -> None:
        with open(os.path.join(SITE, site_pages.SOCIAL_IMAGE), "rb") as handle:
            header = handle.read(26)
        self.assertEqual(header[:8], site_pages.PNG_SIGNATURE)
        # IHDR's bit depth and color type: 8 and 2, truecolor without alpha.
        self.assertEqual((header[24], header[25]), (8, 2))


class TheSecurityPolicyIsPublished(unittest.TestCase):
    """security.txt (RFC 9116) names the private report form and the policy the footer links,
    states each single-valued field once, has not expired, expires within a year, and is served as
    UTF-8 plain text, as the RFC requires."""

    def pairs(self) -> List[Tuple[str, str]]:
        with open(SECURITY_TXT, "rb") as handle:
            raw = handle.read()
        # RFC 9116 lines end in CRLF or LF, and a bare CR would split a line some readers join.
        self.assertNotIn(b"\r", raw.replace(b"\r\n", b""), "a bare CR in security.txt")
        # Its grammar ends every line, the last included, with a line break.
        self.assertTrue(raw.endswith(b"\n"), "security.txt does not end with a line break")
        # A field value is visible characters and spaces, so a tab, a vertical tab or another
        # control character is not one, and a reader may split or drop the line.
        controls = [
            byte for byte in raw if byte < 0x20 and byte not in (0x0A, 0x0D) or byte == 0x7F
        ]
        self.assertEqual(controls, [], "a control character in security.txt")
        # Split on LF alone: `splitlines` also breaks at characters such as U+2028, which RFC 9116
        # does not treat as line ends, so a value holding one would pass as two lines.
        text = raw.decode("utf-8").replace("\r\n", "\n")
        lines = [line for line in text.split("\n") if line and line[0] != "#"]
        for line in lines:
            # A field is a name, a colon straight after it, a space, and a value.
            self.assertRegex(line, r"^[A-Za-z0-9-]+: \S", "not a field line: {!r}".format(line))
        # A list, not a dict, so a field written twice is seen twice rather than collapsed. Field
        # names are case-insensitive in RFC 9116, so they are lowercased, and a line splits on its
        # first colon, since a value such as a URL has more.
        return [
            (name.strip().lower(), value.strip())
            for name, _, value in (line.partition(":") for line in lines)
        ]

    def field(self, name: str) -> str:
        values = [value for field, value in self.pairs() if field == name.lower()]
        self.assertEqual(len(values), 1, "{} must appear exactly once".format(name))
        return values[0]

    def test_security_txt_names_the_report_form_and_the_policy(self) -> None:
        # Contact may repeat in RFC 9116, so the form is asked to be among them.
        contacts = [value for field, value in self.pairs() if field == "contact"]
        for contact in contacts:
            parsed = urlsplit(contact)
            with self.subTest(contact=contact):
                # A URI has no unescaped space, so a value with one is two words, not a link.
                self.assertNotRegex(contact, r"\s", "an unescaped space in a Contact URI")
                # RFC 3986's characters only, and every % starts a two-digit hex escape.
                self.assertRegex(contact, r"^[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+$")
                self.assertNotRegex(contact, r"%(?![0-9A-Fa-f]{2})", "a bad % escape")
                self.assertIn(parsed.scheme, ("https", "mailto"))
                self.assertTrue(parsed.hostname or parsed.scheme == "mailto" and "@" in parsed.path)
        self.assertIn("https://github.com/arubdesu/downtimer/security/advisories/new", contacts)
        self.assertEqual(self.field("Policy"), SECURITY_POLICY)
        self.assertEqual(
            self.field("Canonical"), "https://downtimer.jp.net/.well-known/security.txt"
        )
        self.assertEqual(self.field("Preferred-Languages"), "en")
        self.assertTrue(os.path.isfile(os.path.join(REPO_ROOT, "SECURITY.md")))

    def test_security_txt_has_not_expired_and_expires_within_a_year(self) -> None:
        # Fails once the date passes: RFC 9116 treats an expired file as stale, so the date is
        # moved forward, a year at most, when this fails.
        # Compared as UTC dates, so a file written today with the date a year on passes all day.
        stamp = self.field("Expires")
        # strptime accepts one-digit fields, which RFC 3339's date-time does not.
        self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        expires = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").date()
        today = datetime.datetime.now(datetime.timezone.utc).date()
        self.assertGreater(expires, today)
        self.assertLessEqual(expires - today, datetime.timedelta(days=366))

    def test_the_footer_links_the_policy(self) -> None:
        with open(os.path.join(SITE, "index.html")) as handle:
            text = handle.read()
        footers = re.findall(r"<footer>(.*?)</footer>", text, re.S)
        self.assertEqual(len(footers), 1)
        link = 'href="{}"'.format(SECURITY_POLICY)
        self.assertEqual(text.count(link), 1)
        self.assertIn(link, footers[0])

    def test_headers_serve_security_txt_as_utf8_plain_text(self) -> None:
        # Pages joins a header that two matching rules set, so a `/*`, `/.well-known/*` or
        # absolute-URL rule with its own Content-Type would send two values.
        declared = TheHeaders().declarations("/.well-known/security.txt", "content-type")
        self.assertEqual(declared, [("/.well-known/security.txt", "text/plain; charset=utf-8")])


URL_LITERAL = re.compile(r"[\"']https?://([A-Za-z0-9.-]+)")


def release_domain() -> str:
    """The update host: tools/release.sh's default RELEASE_DOMAIN, the host the app's feed is on."""
    with open(os.path.join(REPO_ROOT, "tools", "release.sh")) as handle:
        script = handle.read()
    found = re.search(r'^RELEASE_DOMAIN="\$\{RELEASE_DOMAIN:-([^}]+)\}"$', script, re.M)
    assert found is not None, "tools/release.sh sets no default RELEASE_DOMAIN"
    return found.group(1)


def daemon_url_hosts() -> Set[str]:
    """Every host in a URL string literal in daemon/*.py, which is where every request is built."""
    hosts: Set[str] = set()
    daemon = os.path.join(REPO_ROOT, "daemon")
    for name in sorted(os.listdir(daemon)):
        if name.endswith(".py"):
            with open(os.path.join(daemon, name)) as handle:
                hosts.update(host.lower() for host in URL_LITERAL.findall(handle.read()))
    return hosts


class ThePrivacySectionNamesEveryHost(unittest.TestCase):
    """The privacy section in docs/getting-started.md names, in backticks, the host of every quoted
    URL literal in daemon/*.py, comments included, plus tools/release.sh's update host and the
    NOT_SCANNED hosts, and every host in a URL literal in app/Sources but APP_NOT_ASKED. A host
    built at run time, or one a URL literal elsewhere names, is not seen. No host is
    exempt: `github.com`, which a row links, is also a host git remotes ask. A URL built from a
    setting, read from an app's bundle or joined from pieces is not seen by this. The splash page
    links it. The scan is checked against the constants the requests are built from, so a
    scan that stopped finding URLs fails rather than passing empty."""

    CONSTANTS = (
        checks_apple.ITUNES_LOOKUP_URL,
        checks_apple.BETA_FEED_URL,
        github_forks.GITHUB_API,
        cask_hints.FULL_LIST_URL,
        cask_hints.CASK_URL,
        recipe_index.INDEX_RAW_URL,
        jetbrains_toolbox.FEED_URL,
        dtconfig.FALLBACK_DEFAULTS["apple"]["sofa_feed_url"],
        dtconfig.FALLBACK_DEFAULTS["apple"]["beta_feed_url"],
        *(feed["url"] for feed in self_updaters.CURATED_FEEDS.values()),
    )

    def section(self) -> str:
        with open(GETTING_STARTED) as handle:
            text = handle.read()
        self.assertIn(PRIVACY_HEADING, text)
        start = text.index(PRIVACY_HEADING)
        end = text.find("\n## ", start + len(PRIVACY_HEADING))
        return text[start : end if end != -1 else len(text)]

    def table(self) -> str:
        """The rows of *What it sends, and where*, so a host mentioned only in prose fails."""
        section = self.section()
        heading = "### What it sends, and where"
        self.assertIn(heading, section)
        start = section.index(heading)
        end = section.find("\n### ", start + len(heading))
        part = section[start : end if end != -1 else len(section)]
        rows = [line for line in part.splitlines() if line.startswith("| ")]
        self.assertGreater(len(rows), 2, "no request table under {}".format(heading))
        return "\n".join(rows)

    def test_the_scan_finds_every_request_constant(self) -> None:
        scanned = daemon_url_hosts()
        for url in self.CONSTANTS:
            with self.subTest(url=url):
                self.assertIn(urlsplit(url).hostname, scanned)

    def test_every_host_the_code_asks_is_named(self) -> None:
        table = self.table()
        hosts = daemon_url_hosts()
        hosts.add(release_domain())
        for host in sorted(hosts):
            with self.subTest(host=host):
                self.assertIn("`{}`".format(host), table)

    # Hosts asked by a request the scan cannot see, because the URL is not a literal in daemon/*.py:
    # the Terraform registry is asked by AutoPkg's audit recipes for each `.terraform.lock.hcl`, and
    # Node.js's site by the Node.js recipe whenever a check runs it for `node`, a mirror set or
    # not, and the App Store's page host by *Open in App Store* or the `open macappstore://...`
    # command an App Store row hands over.
    NOT_SCANNED = ("registry.terraform.io", "nodejs.org", "apps.apple.com")

    def test_every_host_the_scan_cannot_see_is_named(self) -> None:
        table = self.table()
        scanned = daemon_url_hosts()
        for host in self.NOT_SCANNED:
            with self.subTest(host=host):
                # One the scan finds belongs to the scan, so the list stays only what it misses.
                self.assertNotIn(host, scanned)
                self.assertIn("`{}`".format(host), table)

    # Hosts in the Swift app's URL literals that are not asked: an XML namespace and a placeholder.
    APP_NOT_ASKED = ("www.andymatuschak.org", "mirror.example.com")

    def test_every_host_the_app_names_is_named(self) -> None:
        table = self.table()
        hosts: Set[str] = set()
        for folder, _, names in os.walk(os.path.join(REPO_ROOT, "app", "Sources")):
            for name in names:
                if name.endswith(".swift"):
                    with open(os.path.join(folder, name)) as handle:
                        hosts.update(each.lower() for each in URL_LITERAL.findall(handle.read()))
        for host in self.APP_NOT_ASKED:
            with self.subTest(exempt=host):
                # An exemption the scan no longer finds is removed, so the list stays honest.
                self.assertIn(host, hosts)
        for host in sorted(hosts - set(self.APP_NOT_ASKED)):
            with self.subTest(host=host):
                self.assertIn("`{}`".format(host), table)

    def test_the_wording_says_no_file_or_result_is_sent_and_names_the_update_check(self) -> None:
        # A wording check, not a measurement: it holds the guide to the whole sentences that state
        # the promise, so a rewrite that weakens one fails rather than keeping a keyword.
        section = self.section()
        for sentence in (
            "Downtimer's own code sends no file and no check result anywhere.",
            "a processor from a third-party recipe repository can make requests of its own,",
            "Downtimer also runs command-line tools to read their versions,",
            "it runs the copy macOS ships in `/usr/bin`, `/bin`, `/usr/sbin` or `/sbin` too,"
            " whatever `AutopkgCliExecuteVersionFlag` says",
            "It never runs Apple's copy of a tool it only listed.",
            "It never runs Apple's developer tool stubs,",
            "every other copy of such a tool on your `PATH`",
            "with `--version`, `-version` or `version`, and what such a tool reads or sends is the"
            " tool's.",
            "It has no analytics, telemetry, crash reporting or usage counting, and no account.",
            "Each request that compares versions names only what it asks about,",
            "The exceptions, each in its row:",
            "Slack's update feed is asked with this Mac's Darwin version,",
            "your git remotes are asked with your own credentials,",
            "your Node.js mirror is asked with its token, if its URL has one,",
            "AutoPkg's requests to `api.github.com` carry your GitHub token, if you made one,",
            "`git fetch`, if you turn it on, sends the IDs of commits your repositories have.",
            "Its one request to a server its developer runs is the update check",
        ):
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, section)
        for stale in (
            "that is all it says about this Mac",
            "Each request in the table below names",
            "The exceptions are in the table:",
            "the copy of a tracked tool that macOS ships",
        ):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, section)

    def test_the_splash_page_scopes_its_promise(self) -> None:
        # The splash page's own wording, held like the guide's: the update check sends more than
        # what it asks about, so "each request" is scoped to the version comparisons, and both
        # exceptions to "its own code sends no file" are named.
        with open(os.path.join(SITE, "index.html")) as handle:
            text = " ".join(re.sub(r"<[^>]+>", "", handle.read()).split())
        for sentence in (
            "Downtimer's own main logic flow/daemon/operational code sends no file and no check"
            " result anywhere",
            "Each request that compares versions names only what it asks about,",
            "a processor from a third-party recipe can make requests of its own.",
            "It also runs command-line tools to read their versions, and what such a tool reads or"
            " sends is the tool's.",
            "except that Slack's update feed is asked with this Mac's Darwin version, and a"
            " request that needs a credential you set up carries it: your git remotes, your"
            " Node.js mirror and AutoPkg's requests to GitHub.",
            "a credential helper or askpass program a repository's own settings name runs if its"
            " remote asks to log in, among other requests/actions it can be configured to make",
        ):
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, text)
        self.assertNotIn("Each request names only what it asks about", text)
        self.assertNotIn("With AutopkgCliExecuteVersionFlag on, it also runs", text)

    def test_the_readme_states_the_promise_as_the_guide_does(self) -> None:
        # README.md's *Security and privacy* paragraph is the first place a reader meets the
        # promise, so its clauses are held like the splash page's.
        with open(os.path.join(REPO_ROOT, "README.md")) as handle:
            paragraph = next(
                line for line in handle if line.startswith("**Security and privacy.**")
            )
        for clause in (
            "Downtimer's own code sends no file and no check result anywhere",
            "and so can a command-line tool it runs to read its version",
            "each request that compares versions names only what it asks about (except Slack's"
            " feed, asked with the Darwin version, and a request that needs a credential you set"
            " up, which carries it: git remotes, a Node.js mirror and AutoPkg's requests to"
            " GitHub)",
            "its one request to its developer's server is the daily update check",
        ):
            with self.subTest(clause=clause):
                self.assertIn(clause, paragraph)
        self.assertNotIn("each request names only what it asks about", paragraph)

    def test_the_splash_page_links_the_section(self) -> None:
        page = Page(os.path.join(SITE, "index.html"))
        self.assertIn(PRIVACY_ANCHOR, [url for tag, name, url in page.urls])


class TheDocumentsPromptMatchesTheGuide(unittest.TestCase):
    """The Documents prompt's reason in build.sh and item 4 of the guide's *The prompts you will
    see* name the same reads, so neither can claim less than the Git square reads."""

    PHRASES = (
        "repository metadata and application versions",
        "git compares each working tree with its last commit",
        "it reads .pre-commit-config.yaml and the programs its hooks run",
        "the pin audits read .pre-commit-config.yaml and .terraform.lock.hcl in the folders they"
        " search",
        "it reads the changes of those commits and of the newer commits on the remote",
        "Downtimer keeps the results, not the contents of your files.",
    )
    # Denials the reads above contradict: git reads `.gitignore` and changed files.
    DENIALS = ("no other file", "does not read the contents", "not your own files")

    def prompt(self) -> str:
        with open(os.path.join(REPO_ROOT, "build.sh")) as handle:
            script = handle.read()
        found = re.search(
            r"<key>NSDocumentsFolderUsageDescription</key>\s*<string>(.*?)</string>", script, re.S
        )
        assert found is not None, "build.sh has no NSDocumentsFolderUsageDescription"
        return found.group(1)

    def item(self) -> str:
        with open(GETTING_STARTED) as handle:
            items = [line for line in handle if line.startswith("4. **Documents**")]
        self.assertEqual(len(items), 1)
        return items[0].replace("`", "")

    def test_both_name_every_read_and_deny_none(self) -> None:
        for name, text in (("build.sh", self.prompt()), ("guide", self.item())):
            for phrase in self.PHRASES:
                with self.subTest(text=name, phrase=phrase):
                    self.assertIn(phrase, text)
            for denial in self.DENIALS:
                with self.subTest(text=name, denial=denial):
                    self.assertNotIn(denial, text)


class TheSiteIsNotPartOfTheBuild(unittest.TestCase):
    """A page edit must not change the source fingerprint, or build_is_current calls the
    installed app stale for a change that is not in it."""

    def test_site_files_are_not_fingerprinted_and_editing_one_changes_nothing(self) -> None:
        directory = tempfile.mkdtemp(prefix="site-fingerprint-test.")
        self.addCleanup(shutil.rmtree, directory)
        for relative in ("daemon/downtimer.py", "site/index.html", "site/style.css"):
            os.makedirs(os.path.join(directory, os.path.dirname(relative)), exist_ok=True)
            with open(os.path.join(directory, relative), "w") as handle:
                handle.write("before\n")
        before = source_fingerprint.file_digests(directory)
        self.assertEqual(sorted(before), ["daemon/downtimer.py"])
        with open(os.path.join(directory, "site", "index.html"), "w") as handle:
            handle.write("after\n")
        after = source_fingerprint.file_digests(directory)
        self.assertEqual(
            source_fingerprint.combined_fingerprint(before),
            source_fingerprint.combined_fingerprint(after),
        )

    def test_build_sh_reads_nothing_from_site(self) -> None:
        with open(os.path.join(REPO_ROOT, "build.sh")) as handle:
            self.assertNotRegex(handle.read(), r"\bsite/")


if __name__ == "__main__":
    unittest.main()
