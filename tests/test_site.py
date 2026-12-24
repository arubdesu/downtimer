"""site/, the splash page at downtimer.jp.net, checked as files: no part of it is served here.

The page's download link is compared with what tools/release.sh prints for its Downtimer.dmg
upload in a dry run against fakes (test_release_script's fixture), so the page and the release
cannot name different objects. Every page is parsed for scripts, inline styles, external origins
and local references, every rendered page is regenerated from its source, and the build's source
fingerprint is shown to ignore site/ so that editing the page never marks an installed build stale.
"""

import html.parser
import os
import re
import shutil
import sys
import tempfile
import unittest
from typing import Dict, List, Optional, Set, Tuple

import test_release_script

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
)
import site_pages  # noqa: E402  pylint: disable=wrong-import-position
import source_fingerprint  # noqa: E402  pylint: disable=wrong-import-position

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(REPO_ROOT, "site")
DOWNLOAD_URL = "https://upd8s.downtimer.jp.net/Downtimer.dmg"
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
    def test_the_page_links_the_url_release_sh_uploads_as_downtimer_dmg(self) -> None:
        # Empty, so release.sh falls back to its own defaults: the nightly bucket and domain.
        status, output = self.run_release("--dry-run", RELEASE_DOMAIN="", RELEASE_BUCKET="")
        self.assertEqual(status, 0, output)
        alias = re.findall(r"^\S*wrangler r2 object put \S+/(Downtimer\.dmg) ", output, re.M)
        self.assertEqual(alias, ["Downtimer.dmg"], output)
        newest = re.findall(r"^  newest +(\S+)$", output, re.M)
        self.assertEqual(newest, [DOWNLOAD_URL], output)
        page = Page(os.path.join(SITE, "index.html"))
        buttons = [url for tag, name, url in page.urls if url.endswith(".dmg")]
        self.assertEqual(buttons, newest)


# The page's only other links: the public source and its author. Links, never loads.
SOURCE_LINKS = {"https://github.com/arubdesu/downtimer", "https://github.com/arubdesu"}


class ThePagesLoadNothingFromElsewhere(unittest.TestCase):
    def test_the_splash_page_links_out_only_to_the_download_and_the_source(self) -> None:
        page = Page(os.path.join(SITE, "index.html"))
        external = [url for tag, name, url in page.urls if EXTERNAL.match(url)]
        self.assertIn(DOWNLOAD_URL, external)
        self.assertEqual(sorted(set(external) - {DOWNLOAD_URL}), sorted(SOURCE_LINKS))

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
        text = re.sub(r"<[^>]+>", "", found.group(0))
        for phrase in ("written by AI", "app icon", "every design and QA decision"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)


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


class TheRenderedPagesMatchTheirSources(unittest.TestCase):
    def test_every_rendered_page_is_what_its_source_renders_to(self) -> None:
        pages = site_pages.render_pages(REPO_ROOT)
        self.assertEqual(site_pages.stale_pages(REPO_ROOT, pages), [])
        # Every page in site/ is the splash page or a rendered one, so none is edited by hand.
        rendered = sorted(os.path.basename(page) for page in pages)
        self.assertEqual(site_pages_on_disk(), sorted(["index.html", *rendered]))


class TheColorsContrast(unittest.TestCase):
    """Every text color against what it is drawn on, in both schemes, at WCAG's 7:1 (AAA)."""

    PAIRS = (
        ("text", "background"),
        ("muted", "background"),
        ("accent", "background"),
        ("button-text", "accent"),
        ("text", "code-background"),
        ("text", "note-background"),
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
            rules[current][name] = value
        return rules

    def test_the_pages_are_cached_briefly_and_cache_control_is_set_once_per_path(self) -> None:
        rules = self.rules()
        self.assertNotIn("Cache-Control", rules["/*"])
        for path in ("/", "/index.html", "/getting-started", "/getting-started.html"):
            with self.subTest(path=path):
                found = re.search(r"max-age=(\d+)", rules[path]["Cache-Control"])
                assert found is not None
                self.assertLessEqual(int(found.group(1)), 300)

    def test_every_path_gets_the_pages_policy_and_the_security_headers(self) -> None:
        every = self.rules()["/*"]
        self.assertTrue(every["Content-Security-Policy"].startswith(POLICY + ";"))
        self.assertIn("frame-ancestors 'none'", every["Content-Security-Policy"])
        self.assertEqual(every["X-Content-Type-Options"], "nosniff")
        self.assertEqual(every["Referrer-Policy"], "no-referrer")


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
