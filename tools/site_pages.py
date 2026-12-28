#!/usr/bin/env managed_python3
"""Render site/'s pages from the documents in docs/, so no page in site/ is edited by hand.

docs/landing.md becomes the splash page, site/index.html, in a fixed layout: the icon with the
name and tagline, the AI disclosure, one <section> per `## Heading {#id}`, and the footer. Each
other document in SITE_PAGES becomes a page of its own, so a visitor reads it without leaving the
site or depending on GitHub's rendering. Every page is rendered with the Help book's renderer
(tools/help_book.py): it is standard library only, so tests/test_site.py can regenerate every page
under managed_python3 and fail when one differs from its source, and it keeps a fenced command
inside a numbered step inside that step, which Python-Markdown does not. A relative link to a
document the site does not serve renders as its text.

    tools/site_pages.py            # write every page
    tools/site_pages.py --check    # exit 2, naming the page, if any differs from its source
"""

import argparse
import datetime
import html
import os
import re
import struct
import sys
from typing import Dict, List, Sequence, Tuple

import help_book

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE_DIRECTORY = "site"
STYLESHEET = "style.css"
HOME_PAGE = "index.html"
LANDING_DOCUMENT = os.path.join("docs", "landing.md")
# Each rendered page by its source document; a link between two of them points at the page.
SITE_PAGES = (
    (LANDING_DOCUMENT, HOME_PAGE),
    (os.path.join("docs", "getting-started.md"), "getting-started.html"),
)
# The splash page's policy; every page has it, so no page can load what another cannot.
CONTENT_SECURITY_POLICY = "default-src 'self'; img-src 'self'; style-src 'self'"
# The landing document's parts: `name: value` lines between two `---` lines first, comments the
# page drops, each section's heading with its id, and the `---` line the footer follows.
FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
FRONT_MATTER_FIELDS = ("title", "description")
COMMENT = re.compile(r"<!--.*?-->\n?", re.S)
SECTION_HEADING = re.compile(r"^## (.+?) \{#([a-z0-9-]+)\}$")
FOOTER_RULE = "\n---\n"
# A paragraph of only `{.name}` gives the next list or paragraph that class, and `{.name}` right
# after a link gives the link that class.
BLOCK_CLASS = re.compile(r"<p>\{\.([a-z0-9-]+)\}</p>\n<(ul|ol|p)>")
LINK_CLASS = re.compile(r'<a href="([^"]*)">([^<]*)</a>\{\.([a-z0-9-]+)\}')
# The <img> help_book.image_html renders, which sized_images gives the file's width and height.
UNSIZED_IMAGE = re.compile(r'<img src="([^"]*)" alt="([^"]*)" loading="lazy">')
# A code span outside a <pre>, then any punctuation that follows it, which breakable_code keeps on
# the span's last line.
CODE_SPAN = re.compile(r"(?<!<pre>)<code>(.*?)</code>([,.;:)]*)")
# A code span longer than this gets places to break; a shorter one fits the narrowest column.
BREAKABLE_LENGTH = 12
DOCUMENT_TO_SITE = "../site/"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# JPEG start-of-frame markers, which hold the size; C4, C8 and CC are other segments.
JPEG_FRAMES = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
# The hero's icon: Icon Composer's dark render in dark mode, the light one otherwise.
ICON = (
    '<picture>\n<source srcset="icon-dark.png" media="(prefers-color-scheme: dark)">\n'
    '<img src="icon.png" width="160" height="160" alt="The Downtimer app icon">\n</picture>'
)
# Every page's icons: the plain favicon for a browser that ignores `media`, then one for each
# scheme, which a browser that reads `media` prefers as the later match, and the touch icon.
HEAD_ICONS = (
    '<link rel="icon" type="image/png" sizes="64x64" href="favicon.png">\n'
    '<link rel="icon" type="image/png" sizes="64x64" href="favicon.png"'
    ' media="(prefers-color-scheme: light)">\n'
    '<link rel="icon" type="image/png" sizes="64x64" href="favicon-dark.png"'
    ' media="(prefers-color-scheme: dark)">\n'
    '<link rel="apple-touch-icon" sizes="180x180" href="apple-touch-icon.png">\n'
)
# The splash page's link preview, for a chat app or social site that unfurls its URL: Open Graph
# needs absolute URLs, and 1200 by 630 is the size their large previews use.
SITE_URL = "https://downtimer.jp.net/"
SOCIAL_IMAGE = "social.png"
SOCIAL_IMAGE_SIZE = (1200, 630)
SOCIAL_IMAGE_ALT = "The Downtimer app icon on a white background"
# Exit codes, ascending in the order a run can first reach them.
EXIT_SOURCE = 1
EXIT_STALE = 2


class SourceError(Exception):
    """docs/landing.md lacks a part the splash page's layout needs."""


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--root", default=REPO_ROOT, help="the checkout whose docs are read")
    parser.add_argument(
        "--check", action="store_true", help="write nothing; exit 2 if a page is stale"
    )
    arguments = parser.parse_args(argv)
    try:
        pages = render_pages(arguments.root)
    except SourceError as error:
        print("FATAL: {}".format(error), file=sys.stderr)
        return EXIT_SOURCE
    stale = stale_pages(arguments.root, pages)
    if arguments.check:
        for page in stale:
            print("{} differs from its source; run tools/site_pages.py".format(page))
        return EXIT_STALE if stale else 0
    for page in stale:
        with open(os.path.join(arguments.root, page), "w") as handle:
            handle.write(pages[page])
        print("{} wrote {}".format(utc_stamp(), page))
    return 0


def utc_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def render_pages(root: str) -> Dict[str, str]:
    """Each page's HTML by its path from the checkout's root."""
    # A dict comprehension of each source document's file name and the page it renders to.
    links: Dict[str, str] = {os.path.basename(document): page for document, page in SITE_PAGES}
    pages: Dict[str, str] = {}
    for document, page in SITE_PAGES:
        with open(os.path.join(root, document)) as handle:
            markdown = handle.read()
        if page == HOME_PAGE:
            # The empty name maps to the page itself, so a link to `#updates` stays a link.
            pages[os.path.join(SITE_DIRECTORY, page)] = landing_html(markdown, {**links, "": ""})
            continue
        title = help_book.plain_text(markdown.split("\n", 1)[0].lstrip("#").strip())
        body = breakable_code(
            sized_images(help_book.render_markdown(markdown, links, 0), root, document)
        )
        pages[os.path.join(SITE_DIRECTORY, page)] = page_html(title, body, document)
    return pages


def breakable_code(body: str) -> str:
    """Each code span outside a <pre> with a <wbr> before each `.` and `/` and after each `_` when
    it is longer than BREAKABLE_LENGTH, none at either end, so a long host or path breaks between
    its parts, not at any letter. The span is already escaped, and no entity holds a `.`, `/` or
    `_`, so no <wbr> lands inside one, and a <wbr> adds no character to what is copied. Punctuation
    right after a span goes with it into a `nowrap-tail` <span>, so a comma never starts a line."""

    def broken(found: "re.Match[str]") -> str:
        code, tail = found.groups()
        if len(html.unescape(code)) > BREAKABLE_LENGTH:
            code = re.sub(r"(?<=.)([./])(?=.)", r"<wbr>\1", code)
            code = re.sub(r"_(?=.)", "_<wbr>", code)
        if not tail:
            return "<code>{}</code>".format(code)
        return '<span class="nowrap-tail"><code>{}</code>{}</span>'.format(code, tail)

    return CODE_SPAN.sub(broken, body)


def sized_images(body: str, root: str, document: str) -> str:
    """Each image with its file's width and height, so the page does not move as it loads, and its
    path from site/. An image whose file is not in site/, or is not a PNG or JPEG, is refused."""

    def sized(found: "re.Match[str]") -> str:
        # A document names the file from docs/, as GitHub shows it, and the page from site/.
        source = html.unescape(found.group(1))
        if source.startswith(DOCUMENT_TO_SITE):
            source = source[len(DOCUMENT_TO_SITE) :]
        path = os.path.join(root, SITE_DIRECTORY, source)
        if re.match(r"^[a-z][a-z0-9+.-]*:|^/|\.\./", source, re.I) or not os.path.isfile(path):
            raise SourceError("{} names {}, which is not a file in site/".format(document, source))
        width, height = image_size(path)
        return '<img src="{}" alt="{}" width="{}" height="{}" loading="lazy">'.format(
            html.escape(source, quote=True), found.group(2), width, height
        )

    return UNSIZED_IMAGE.sub(sized, body)


def image_size(path: str) -> Tuple[int, int]:
    """A PNG's or JPEG's width and height in pixels, read from its header."""
    with open(path, "rb") as handle:
        data = handle.read()
    if data.startswith(PNG_SIGNATURE):
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    if data.startswith(b"\xff\xd8"):
        offset = 2
        # Walk the segments: each is FF, a marker byte and a two-byte length that counts itself.
        while offset + 4 <= len(data) and data[offset] == 0xFF:
            marker = data[offset + 1]
            (length,) = struct.unpack(">H", data[offset + 2 : offset + 4])
            if marker in JPEG_FRAMES:
                height, width = struct.unpack(">HH", data[offset + 5 : offset + 9])
                return width, height
            offset += 2 + length
    raise SourceError("{} is not a PNG or JPEG whose size can be read".format(path))


def landing_html(markdown: str, links: Dict[str, str]) -> str:
    """The splash page from docs/landing.md: front matter, the `#` heading and its tagline, the
    `>` disclosure, the `## Heading {#id}` sections, and the footer after a `---` line."""
    found = FRONT_MATTER.match(markdown)
    if found is None:
        raise SourceError("{} does not open with --- front matter".format(LANDING_DOCUMENT))
    # A dict comprehension of each `name: value` line, the value without the quotes YAML allows.
    fields = {
        name.strip(): value.strip().strip('"')
        for name, _, value in (line.partition(":") for line in found.group(1).split("\n"))
    }
    missing = [name for name in FRONT_MATTER_FIELDS if not fields.get(name)]
    if missing:
        raise SourceError("{}'s front matter has no {}".format(LANDING_DOCUMENT, missing))
    content = COMMENT.sub("", markdown[found.end() :])
    main_text, _, footer = content.partition(FOOTER_RULE)
    # Split at each `## ` line, kept: the hero, then each heading followed by its text.
    hero, *sections = re.split(r"^(## .*)$", main_text, flags=re.M)
    name_line, *hero_lines = hero.strip().split("\n")
    if help_book.heading_level(name_line) != 1:
        raise SourceError("{} has no # heading before its sections".format(LANDING_DOCUMENT))
    tagline = " ".join(line.strip() for line in hero_lines if not line.startswith(">"))
    quoted = "\n".join(line[1:].strip() for line in hero_lines if line.startswith(">"))
    disclosure = help_book.render_markdown(quoted, links, 0)
    if not disclosure.startswith("<p><strong>"):
        raise SourceError("{}'s > disclosure does not open with bold text".format(LANDING_DOCUMENT))
    disclosure = disclosure.replace("<strong>", '<strong id="disclosure-heading">', 1)
    rendered: List[str] = []
    # Pairs of each section's heading line and its text, from alternate items of the split.
    for heading, text in zip(sections[0::2], sections[1::2]):
        marked = SECTION_HEADING.match(heading)
        if marked is None:
            raise SourceError("{!r} in {} has no {{#id}}".format(heading, LANDING_DOCUMENT))
        title, anchor = marked.groups()
        rendered.append(
            '<section id="{0}" aria-labelledby="{0}-heading">\n<h2 id="{0}-heading">{1}</h2>\n'
            "{2}\n</section>".format(
                anchor, help_book.inline(title, links), help_book.render_markdown(text, links, 0)
            )
        )
    page = (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        '<meta name="description" content="{description}">\n'
        "<title>{title}</title>\n"
        '<meta property="og:type" content="website">\n'
        '<meta property="og:site_name" content="Downtimer">\n'
        '<meta property="og:title" content="{title}">\n'
        '<meta property="og:description" content="{description}">\n'
        '<meta property="og:url" content="{url}">\n'
        '<meta property="og:image" content="{url}{image}">\n'
        '<meta property="og:image:width" content="{image_width}">\n'
        '<meta property="og:image:height" content="{image_height}">\n'
        '<meta property="og:image:alt" content="{image_alt}">\n'
        '<meta name="twitter:card" content="summary_large_image">\n'
        '{icons}<link rel="stylesheet" href="{style}">\n</head>\n<body>\n'
        '<header class="hero">\n{icon}\n<h1>{name}</h1>\n<p class="tagline">{tagline}</p>\n'
        "</header>\n<main>\n"
        '<aside class="disclosure" role="note" aria-labelledby="disclosure-heading">\n'
        "{disclosure}\n</aside>\n{sections}\n</main>\n<footer>\n{footer}\n</footer>\n"
        "</body>\n</html>\n"
    ).format(
        policy=CONTENT_SECURITY_POLICY,
        description=html.escape(fields["description"]),
        title=html.escape(fields["title"]),
        url=SITE_URL,
        image=SOCIAL_IMAGE,
        image_width=SOCIAL_IMAGE_SIZE[0],
        image_height=SOCIAL_IMAGE_SIZE[1],
        image_alt=html.escape(SOCIAL_IMAGE_ALT),
        style=STYLESHEET,
        icon=ICON,
        icons=HEAD_ICONS,
        name=help_book.inline(name_line.lstrip("#").strip(), links),
        tagline=help_book.inline(tagline.strip(), links),
        disclosure=disclosure,
        sections="\n".join(rendered),
        footer=help_book.render_markdown(footer, links, 0),
    )
    page = BLOCK_CLASS.sub(r'<\2 class="\1">', page)
    return LINK_CLASS.sub(r'<a class="\3" href="\1">\2</a>', page)


def stale_pages(root: str, pages: Dict[str, str]) -> List[str]:
    """The pages whose file is missing or differs from what render_pages makes."""
    stale = []
    for page, text in sorted(pages.items()):
        try:
            with open(os.path.join(root, page)) as handle:
                current = handle.read()
        except FileNotFoundError:
            current = None
        if current != text:
            stale.append(page)
    return stale


def page_html(title: str, body: str, document: str) -> str:
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta http-equiv="Content-Security-Policy" content="{policy}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        "<title>{title} - Downtimer</title>\n"
        '{icons}<link rel="stylesheet" href="{style}">\n</head>\n<body class="document">\n'
        '<header><nav aria-label="Site"><a href="{home}">Downtimer</a></nav></header>\n'
        "<main>\n{body}\n</main>\n"
        "<footer><p>Rendered from <code>{document}</code> in the "
        '<a href="https://github.com/arubdesu/downtimer">Downtimer source</a>. '
        "The documents this page names are in that source.</p></footer>\n"
        "</body>\n</html>\n"
    ).format(
        policy=CONTENT_SECURITY_POLICY,
        title=html.escape(title),
        style=STYLESHEET,
        home=HOME_PAGE,
        icons=HEAD_ICONS,
        body=body,
        document=html.escape(document),
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
