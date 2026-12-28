#!/usr/bin/env managed_python3
"""Build Downtimer.help, the Apple Help book the status menu's *Help* opens, from the docs.

No page is written as HTML by hand. Each walkthrough in docs/common-downtime-tasks.md becomes a page
named and anchored by its `**Walkthrough key:**`; docs/help/front-page.md becomes the front page,
followed by a generated list of every walkthrough; docs/help/lights.md and docs/work-mac.md become
one page each. An image a page shows from docs/help/images/ is copied into the book beside the
pages, and any other image fails the build. `/usr/bin/hiutil` indexes the pages, anchors included,
so Help Viewer can search them and `NSHelpManager.openHelpAnchor(_:inBook:)` can open one
walkthrough by its key.

Standard library only, so build.sh runs it under managed_python3 with no venv. The
Markdown renderer is its own: Python-Markdown, which tools/docs_to_pdf.py uses, renders a fenced
block inside a list item as an inline code span followed by stray backticks, and nearly every
walkthrough step is a fenced command inside a numbered list.

    tools/help_book.py --output /tmp/Downtimer.help --version 20261212.1015
"""

import argparse
import datetime
import html
import os
import plistlib
import re
import shutil
import subprocess
import sys
from typing import Callable, Dict, List, Sequence, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASKS_DOCUMENT = os.path.join("docs", "common-downtime-tasks.md")
WORK_MAC_DOCUMENT = os.path.join("docs", "work-mac.md")
# The Help book's own pages, written for a person using the app rather than one changing it.
FRONT_PAGE_DOCUMENT = os.path.join("docs", "help", "front-page.md")
LIGHTS_DOCUMENT = os.path.join("docs", "help", "lights.md")
# The only folder a page's image may come from, and the folder it is copied to beside the pages.
IMAGE_FOLDER = os.path.join("docs", "help", "images")
IMAGE_DIRECTORY = "images"
# An image's file name, which becomes a path in the book, so anything else is refused.
IMAGE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.(png|jpe?g|gif)$")
DEFAULT_OUTPUT = os.path.join(REPO_ROOT, "build", "Downtimer.help")
# The book's CFBundleIdentifier. The app's Info.plist names the book by this value in
# CFBundleHelpBookName, and build.sh writes that key, so the two are one contract.
BOOK_IDENTIFIER = "com.github.arubdesu.downtimer.help"
BOOK_TITLE = "Downtimer Help"
LOCALIZATION = "en.lproj"
ACCESS_PAGE = "index.html"
WORK_MAC_PAGE = "work-mac.html"
LIGHTS_PAGE = "lights.html"
# Every document with a page of its own, and that page; a walkthrough's page is named by its key.
# A link between two of these documents points at the other's page.
DOCUMENT_PAGES = (
    (FRONT_PAGE_DOCUMENT, ACCESS_PAGE),
    (LIGHTS_DOCUMENT, LIGHTS_PAGE),
    (WORK_MAC_DOCUMENT, WORK_MAC_PAGE),
)
WALKTHROUGH_DIRECTORY = "walkthroughs"
STYLESHEET = "style.css"
# Two indexes, the way Apple's own Offline.help is laid out: Help Viewer on current macOS reads the
# Core Spotlight one named by HPDBookCSIndexPath, and HPDBookIndexPath names the older format.
CS_INDEX = "Downtimer.cshelpindex"
LSM_INDEX = "Downtimer.helpindex"
HIUTIL = "/usr/bin/hiutil"
HIUTIL_TIMEOUT = 120
# Keys become file names and anchors, so anything outside this set is refused rather than escaped.
KEY_LINE = re.compile(r"^\s*- \*\*Walkthrough key:\*\* `([^`]*)`\s*$")
VALID_KEY = re.compile(r"^[a-z0-9][a-z0-9-]*$")
HEADING = re.compile(r"^(#{1,6}) (.+?)\s*$")
LIST_ITEM = re.compile(r"^( *)([-*]|\d+\.) +(.*)$")
# `![alt](source)`, and the <img> tag image_html renders it as.
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
IMAGE_TAG = re.compile(r'<img src="([^"]*)" alt="([^"]*)" loading="lazy">')
TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")
# Colors from site/style.css, whose pairs tests/test_site.py holds to 7:1. The page is a light
# gray behind a white column, with the book's name in a band across the top; dark mode swaps each.
STYLE = """:root { color-scheme: light dark; --page: #f2f2f4; --column: #ffffff; --text: #1d1d1f;
  --muted: #4a4a4f; --accent: #1a5670; --band: #1a5670; --band-text: #ffffff; --rule: #d2d2d7;
  --code: #f2f2f4; --heading-band: #eef4f7; }
@media (prefers-color-scheme: dark) { :root { --page: #111113; --column: #1c1c1e;
  --text: #f2f2f7; --muted: #c7c7cc; --accent: #8fd0ea; --band: #1f2a30; --band-text: #8fd0ea;
  --rule: #48484a; --code: #2c2c2e; --heading-band: #1f2a30; } }
body { font-family: -apple-system, 'Helvetica Neue', sans-serif; font-size: 13px;
  line-height: 1.45; margin: 0; background: var(--page); color: var(--text); }
header { background: var(--band); color: var(--band-text); padding: 10px 24px;
  font-size: 13px; font-weight: 600; }
header a { color: var(--band-text); text-decoration: none; }
header a:hover { text-decoration: underline; }
main { max-width: 720px; margin: 16px auto 24px; padding: 4px 24px 20px;
  background: var(--column); border: 1px solid var(--rule); border-radius: 8px; }
a { color: var(--accent); }
h1, h2, h3 { line-height: 1.25; }
h1 { font-size: 22px; padding-bottom: 6px; border-bottom: 2px solid var(--accent); }
h2 { font-size: 17px; margin: 24px -24px 8px; padding: 5px 24px;
  background: var(--heading-band); border-left: 4px solid var(--accent); }
h3 { font-size: 14px; color: var(--muted); }
code, pre { font-family: Menlo, monospace; font-size: 12px; }
pre { background: var(--code); padding: 8px; white-space: pre-wrap; border-radius: 4px; }
img { max-width: 100%; height: auto; border: 1px solid var(--rule); border-radius: 6px; }
table { border-collapse: collapse; } td, th { border: 1px solid var(--rule); padding: 3px 6px; }
th { text-align: left; }
"""
# Exit codes, ascending in the order a run can first reach them.
EXIT_SOURCE = 1
EXIT_NOT_THIS_BOOK = 2
EXIT_INDEX = 3

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


class BookError(Exception):
    """A book that cannot be built as the sources describe, with the exit code main() returns."""

    def __init__(self, message: str, code: int) -> None:
        # Both arguments reach Exception, so a copy or a pickle rebuilds the error whole.
        super().__init__(message, code)
        self.message = message
        self.code = code

    def __str__(self) -> str:
        return self.message


def main(argv: Sequence[str]) -> int:
    started = datetime.datetime.now(datetime.timezone.utc)
    print("{} building the help book".format(started.strftime("%Y-%m-%dT%H:%M:%SZ")))
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--output", default=DEFAULT_OUTPUT, help="the .help bundle to write")
    # Help Viewer caches a book by identifier and version, so build.sh passes its build stamp and
    # a rebuilt book is never served from the cache of the last one.
    parser.add_argument("--version", default="1", help="the book's CFBundleVersion")
    parser.add_argument("--root", default=REPO_ROOT, help="the checkout whose docs are read")
    arguments = parser.parse_args(argv)
    try:
        sources = read_sources(arguments.root)
        image_folder = os.path.join(arguments.root, IMAGE_FOLDER)
        keys = build_book(
            sources, arguments.output, arguments.version, subprocess.run, image_folder
        )
    except BookError as error:
        print("FATAL: {}".format(error), file=sys.stderr)
        return error.code
    finished = datetime.datetime.now(datetime.timezone.utc)
    print(
        "{} wrote {} ({} walkthroughs) in {:.1f}s".format(
            finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
            arguments.output,
            len(keys),
            (finished - started).total_seconds(),
        )
    )
    return 0


def read_sources(root: str) -> Dict[str, str]:
    """Every document the book is made from, by its path relative to `root`."""
    sources: Dict[str, str] = {}
    # The tasks document, then each document with a page of its own, unpacked from a generator.
    for relative in (TASKS_DOCUMENT, *(document for document, _ in DOCUMENT_PAGES)):
        try:
            with open(os.path.join(root, relative), encoding="utf-8") as handle:
                sources[relative] = handle.read()
        except OSError as error:
            raise BookError("cannot read {}: {}".format(relative, error), EXIT_SOURCE) from error
    return sources


def build_book(
    sources: Dict[str, str], output: str, version: str, runner: Runner, image_folder: str = ""
) -> List[str]:
    """Write the bundle at `output` and return the walkthrough keys it has a page for. Each image a
    page shows is copied from `image_folder`, the checkout's docs/help/images, into the book.

    Written beside `output` and moved into place once indexed, so a failure leaves no half-built
    book where build.sh copies from. An existing `output` is replaced only when it is this book,
    asked before anything is written, so a mistyped `--output` costs nothing.
    """
    refuse_other_bundle(output)
    walkthroughs = walkthrough_sections(sources[TASKS_DOCUMENT])
    if not walkthroughs:
        raise BookError("{} names no walkthrough key".format(TASKS_DOCUMENT), EXIT_SOURCE)
    for document, _ in DOCUMENT_PAGES:
        # A page's title is its first line's heading, so a document without one has no title.
        if heading_level(sources[document].split("\n", 1)[0]) != 1:
            raise BookError("{} does not open with a # heading".format(document), EXIT_SOURCE)
    pages = book_pages(walkthroughs, sources, image_folder)
    partial = output.rstrip("/") + ".partial"
    shutil.rmtree(partial, ignore_errors=True)
    localized = os.path.join(partial, "Contents", "Resources", LOCALIZATION)
    for relative, page in pages.items():
        path = os.path.join(localized, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(page)
    for name in shown_images(pages):
        os.makedirs(os.path.join(localized, IMAGE_DIRECTORY), exist_ok=True)
        shutil.copyfile(
            os.path.join(image_folder, name), os.path.join(localized, IMAGE_DIRECTORY, name)
        )
    with open(os.path.join(partial, "Contents", "Info.plist"), "wb") as handle:
        plistlib.dump(book_info(version), handle)
    keys = [key for key, _ in walkthroughs]
    index_pages(localized, keys, runner)
    replace_book(partial, output)
    return keys


def refuse_other_bundle(output: str) -> None:
    if not os.path.exists(output):
        return
    try:
        with open(os.path.join(output, "Contents", "Info.plist"), "rb") as handle:
            existing = plistlib.load(handle).get("CFBundleIdentifier")
    except (OSError, plistlib.InvalidFileException):
        existing = None
    if existing != BOOK_IDENTIFIER:
        raise BookError("{} exists and is not this help book".format(output), EXIT_NOT_THIS_BOOK)


def walkthrough_sections(markdown: str) -> List[Tuple[str, str]]:
    """(key, section) per `**Walkthrough key:**` line, in document order.

    The section is what the app's (i) shows, found the way `Walkthrough.section(key:in:)` finds it:
    from the nearest heading above the key line to the next heading at that level or higher.
    """
    lines = markdown.split("\n")
    levels = [heading_level(line) for line in lines]
    sections: List[Tuple[str, str]] = []
    seen = set()
    for number, line in enumerate(lines):
        found = KEY_LINE.match(line)
        if not found:
            continue
        key = found.group(1)
        if not VALID_KEY.match(key):
            raise BookError("walkthrough key {!r} is not [a-z0-9-]".format(key), EXIT_SOURCE)
        if key in seen:
            raise BookError("walkthrough key {!r} appears twice".format(key), EXIT_SOURCE)
        seen.add(key)
        # A list comprehension of the heading lines above the key line; the last is its section's.
        above = [index for index in range(number) if levels[index] > 0]
        if not above:
            raise BookError("walkthrough key {!r} is under no heading".format(key), EXIT_SOURCE)
        start = above[-1]
        end = next(
            (index for index in range(start + 1, len(lines)) if 0 < levels[index] <= levels[start]),
            len(lines),
        )
        sections.append((key, "\n".join(lines[start:end]).strip()))
    return sections


def heading_level(line: str) -> int:
    found = HEADING.match(line)
    return len(found.group(1)) if found else 0


def book_pages(
    walkthroughs: List[Tuple[str, str]], sources: Dict[str, str], image_folder: str = ""
) -> Dict[str, str]:
    """Each page's HTML by its path inside the localized folder, the stylesheet included."""
    pages: Dict[str, str] = {STYLESHEET: STYLE}
    # Links between documents that are both in the book point at the page; any other relative link
    # names a file the book does not contain, so it renders as its text. Dict comprehensions of
    # each document's file name and its page, from the book's root and from one folder below it.
    root_links: Dict[str, str] = {
        os.path.basename(document): page for document, page in DOCUMENT_PAGES
    }
    nested_links: Dict[str, str] = {name: "../" + page for name, page in root_links.items()}
    contents: List[str] = []
    for key, section in walkthroughs:
        title = plain_text(section.split("\n", 1)[0].lstrip("#").strip())
        relative = "{}/{}.html".format(WALKTHROUGH_DIRECTORY, key)
        level = heading_level(section.split("\n", 1)[0])
        # The anchor openHelpAnchor resolves: `name` for hiutil's anchor index, `id` for the page.
        rendered = render_markdown(section, nested_links, level - 1)
        body = '<a name="{0}" id="{0}"></a>\n{1}'.format(
            key, book_images(rendered, TASKS_DOCUMENT, "../", image_folder)
        )
        pages[relative] = page_html(title, body, "../")
        contents.append('<li><a href="{}">{}</a></li>'.format(relative, html.escape(title)))
    for document, page in DOCUMENT_PAGES:
        markdown = sources[document]
        body = book_images(render_markdown(markdown, root_links, 0), document, "", image_folder)
        if page != ACCESS_PAGE:
            title = plain_text(markdown.split("\n", 1)[0].lstrip("#").strip())
            pages[page] = page_html(title, body, "")
            continue
        # The front page ends with every walkthrough, listed here so the list cannot miss one.
        body += '\n<h2 id="walkthroughs">Walkthroughs</h2>\n<ul>\n{}\n</ul>'.format(
            "\n".join(contents)
        )
        pages[page] = page_html(BOOK_TITLE, body, "", front_page=True)
    return pages


def plain_text(markdown: str) -> str:
    """A heading as a title reads: code, emphasis and link markup removed."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", markdown)
    return text.replace("`", "").replace("**", "").replace("*", "")


def render_markdown(markdown: str, links: Dict[str, str], heading_offset: int) -> str:
    """The subset of Markdown the docs use, as HTML: headings, paragraphs, nested lists, fenced
    code at any indent, pipe tables, and inline code, emphasis and links. Headings move up by
    `heading_offset`, so a page's first heading is its <h1>."""
    return render_blocks(markdown.split("\n"), links, heading_offset)


def render_blocks(lines: List[str], links: Dict[str, str], offset: int) -> str:
    rendered: List[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        if not stripped:
            index += 1
        elif stripped.startswith("```"):
            code, index = fenced_code(lines, index)
            rendered.append(code)
        elif heading_level(line):
            found = HEADING.match(line)
            assert found is not None
            level = max(1, min(6, len(found.group(1)) - offset))
            rendered.append(
                '<h{0} id="{1}">{2}</h{0}>'.format(
                    level, slug(plain_text(found.group(2))), inline(found.group(2), links)
                )
            )
            index += 1
        elif (
            stripped.startswith("|")
            and index + 1 < len(lines)
            and TABLE_RULE.match(lines[index + 1].strip())
        ):
            table, index = pipe_table(lines, index, links)
            rendered.append(table)
        elif LIST_ITEM.match(line):
            listed, index = markdown_list(lines, index, links, offset)
            rendered.append(listed)
        else:
            paragraph = [stripped]
            index += 1
            while index < len(lines) and lines[index].strip() and not starts_block(lines[index]):
                paragraph.append(lines[index].strip())
                index += 1
            rendered.append("<p>{}</p>".format(inline(" ".join(paragraph), links)))
    return "\n".join(rendered)


def starts_block(line: str) -> bool:
    stripped = line.strip()
    return bool(
        stripped.startswith("```")
        or heading_level(line)
        or LIST_ITEM.match(line)
        or stripped.startswith("|")
    )


def fenced_code(lines: List[str], index: int) -> Tuple[str, int]:
    """A fenced block and the index past its closing fence. Its lines lose the fence's own indent,
    which is the list nesting, so a command reads as a shell will receive it."""
    indent = len(lines[index]) - len(lines[index].lstrip())
    body: List[str] = []
    index += 1
    while index < len(lines) and not lines[index].strip().startswith("```"):
        line = lines[index]
        body.append(line[indent:] if not line[:indent].strip() else line.lstrip())
        index += 1
    return "<pre><code>{}</code></pre>".format(html.escape("\n".join(body))), index + 1


def pipe_table(lines: List[str], index: int, links: Dict[str, str]) -> Tuple[str, int]:
    rows: List[List[str]] = []
    while index < len(lines) and lines[index].strip().startswith("|"):
        # A list comprehension of the cells between the outer pipes, each stripped.
        rows.append([cell.strip() for cell in lines[index].strip().strip("|").split("|")])
        index += 1
    header, body = rows[0], rows[2:]
    heading = "".join(cell_html("th", cell, links) for cell in header)
    parts = ["<table>", "<tr>{}</tr>".format(heading)]
    for row in body:
        parts.append("<tr>{}</tr>".format("".join(cell_html("td", cell, links) for cell in row)))
    parts.append("</table>")
    return "\n".join(parts), index


def cell_html(tag: str, cell: str, links: Dict[str, str]) -> str:
    return "<{0}>{1}</{0}>".format(tag, inline(cell, links))


def markdown_list(
    lines: List[str], index: int, links: Dict[str, str], offset: int
) -> Tuple[str, int]:
    """One list and the index past it. An item owns every following line indented to its text, and
    blank lines between them, so a fenced command under a numbered step stays in that step."""
    first = LIST_ITEM.match(lines[index])
    assert first is not None
    base_indent = len(first.group(1))
    ordered = first.group(2)[0].isdigit()
    items: List[str] = []
    while index < len(lines):
        found = LIST_ITEM.match(lines[index])
        if (
            not found
            or len(found.group(1)) != base_indent
            or found.group(2)[0].isdigit() != ordered
        ):
            break
        content_indent = len(lines[index]) - len(found.group(3))
        item_lines = [found.group(3)]
        index += 1
        while index < len(lines):
            line = lines[index]
            indent = len(line) - len(line.lstrip())
            if not line.strip():
                item_lines.append("")
            elif indent >= content_indent:
                item_lines.append(line[content_indent:])
            elif item_lines[-1].strip() and not starts_block(line):
                item_lines.append(line.strip())
            else:
                break
            index += 1
        while item_lines and not item_lines[-1].strip():
            item_lines.pop()
        body = render_blocks(item_lines, links, offset)
        # A one-paragraph item is a tight item: its text without the <p> around it.
        if body.startswith("<p>") and body.endswith("</p>") and body.count("<p>") == 1:
            body = body[3:-4]
        items.append("<li>{}</li>".format(body))
    tag = "ol" if ordered else "ul"
    start = ""
    if ordered and not first.group(2).startswith("1."):
        start = ' start="{}"'.format(first.group(2).rstrip("."))
    return "<{0}{1}>\n{2}\n</{0}>".format(tag, start, "\n".join(items)), index


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def inline(text: str, links: Dict[str, str]) -> str:
    """Inline Markdown as HTML. Code spans are set aside first, so nothing inside one is read as
    emphasis or a link, then put back once the rest is escaped and marked up."""
    spans: List[str] = []

    def set_aside(found: "re.Match[str]") -> str:
        spans.append("<code>{}</code>".format(html.escape(found.group(2).strip())))
        return "\x00{}\x00".format(len(spans) - 1)

    def image_aside(found: "re.Match[str]") -> str:
        spans.append(image_html(found.group(1), found.group(2)))
        return "\x00{}\x00".format(len(spans) - 1)

    text = re.sub(r"(`+)(.+?)\1", set_aside, text)
    # Images are set aside before escaping too, so their alt text is escaped once, quotes included,
    # and the link rule below cannot read `[alt](src)` as a link.
    text = IMAGE.sub(image_aside, text)
    text = html.escape(text, quote=False)
    # A lambda resolving each link's target, which drops the link when the book has no page for it.
    text = re.sub(
        r"\[([^\]]+)\]\(([^)\s]+)\)",
        lambda found: link_html(found.group(1), found.group(2), links),
        text,
    )
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<![\w*])\*(?![\s*])(.+?)(?<![\s*])\*(?![\w*])", r"<em>\1</em>", text)
    # A lambda putting each code span back by its number.
    return re.sub(r"\x00(\d+)\x00", lambda found: spans[int(found.group(1))], text)


def image_html(alt: str, source: str) -> str:
    """`![alt](source)` as an <img>, with no size: tools/site_pages.py adds the size from the file,
    and book_images points it at the book's copy."""
    return '<img src="{}" alt="{}" loading="lazy">'.format(
        html.escape(source, quote=True), html.escape(alt, quote=True)
    )


def book_images(rendered: str, document: str, to_root: str, image_folder: str) -> str:
    """Each <img> pointed at the book's images/ folder. Its source names the file from `document`,
    as GitHub shows it, and must be a PNG, JPEG or GIF directly in docs/help/images that exists
    in `image_folder`. A remote, absolute or missing image is exit 1, so no page shows a hole."""

    def pointed(found: "re.Match[str]") -> str:
        source = html.unescape(found.group(1))
        named = os.path.normpath(os.path.join(os.path.dirname(document), source))
        name = os.path.basename(named)
        if (
            re.match(r"^[a-z][a-z0-9+.-]*:|^/", source, re.I)
            or os.path.dirname(named) != IMAGE_FOLDER
            or not IMAGE_NAME.match(name)
        ):
            raise BookError(
                "{} shows {}, and the Help book takes only a PNG, JPEG or GIF in {}".format(
                    document, source, IMAGE_FOLDER
                ),
                EXIT_SOURCE,
            )
        if not image_folder or not os.path.isfile(os.path.join(image_folder, name)):
            missing = "{} shows {}, which does not exist".format(document, source)
            raise BookError(missing, EXIT_SOURCE)
        return '<img src="{}{}/{}" alt="{}" loading="lazy">'.format(
            to_root, IMAGE_DIRECTORY, html.escape(name, quote=True), found.group(2)
        )

    return IMAGE_TAG.sub(pointed, rendered)


def shown_images(pages: Dict[str, str]) -> List[str]:
    """The file name of every image any page shows, each once."""
    # A set comprehension over every page's <img> tags, each kept as its source's file name.
    names = {
        os.path.basename(source) for page in pages.values() for source, _ in IMAGE_TAG.findall(page)
    }
    return sorted(names)


def link_html(label: str, target: str, links: Dict[str, str]) -> str:
    if re.match(r"^(https?|mailto):", target):
        return '<a href="{}">{}</a>'.format(html.escape(target), label)
    path, _, fragment = target.partition("#")
    # A link to `#anchor` looks up the empty name, which only a caller that maps "" to its own
    # page has (tools/site_pages.py's splash page), so the book drops such a link as before.
    page = links.get(os.path.basename(path))
    if page is None:
        return label
    return '<a href="{}{}">{}</a>'.format(page, "#" + fragment if fragment else "", label)


def page_html(title: str, body: str, to_root: str, front_page: bool = False) -> str:
    # AppleTitle marks the access page as the book's front page; robots "anchors" asks hiutil to
    # index this page's anchors, which openHelpAnchor needs.
    apple_title = (
        '<meta name="AppleTitle" content="{}">\n'.format(html.escape(BOOK_TITLE))
        if front_page
        else ""
    )
    # The band across the top names the book, and on every page but the front one links to it.
    band = (
        html.escape(BOOK_TITLE)
        if front_page
        else '<a href="{}{}">{}</a>'.format(to_root, ACCESS_PAGE, html.escape(BOOK_TITLE))
    )
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        "<title>{title}</title>\n{apple_title}"
        '<meta name="robots" content="anchors">\n'
        '<link rel="stylesheet" href="{root}{style}">\n</head>\n<body>\n'
        "<header>{band}</header>\n<main>\n{body}\n</main>\n</body>\n</html>\n"
    ).format(
        title=html.escape(title),
        apple_title=apple_title,
        root=to_root,
        style=STYLESHEET,
        band=band,
        body=body,
    )


def book_info(version: str) -> Dict[str, str]:
    return {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleIdentifier": BOOK_IDENTIFIER,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "Downtimer",
        "CFBundlePackageType": "BNDL",
        "CFBundleShortVersionString": version,
        "CFBundleSignature": "hbwr",
        "CFBundleVersion": version,
        "HPDBookAccessPath": ACCESS_PAGE,
        "HPDBookCSIndexPath": CS_INDEX,
        "HPDBookIndexPath": LSM_INDEX,
        "HPDBookTitle": BOOK_TITLE,
        "HPDBookType": "3",
    }


def index_pages(localized: str, keys: List[str], runner: Runner) -> None:
    """Both indexes, then the Core Spotlight one listed back to confirm every walkthrough's anchor
    is in it: an index hiutil wrote without the anchors still opens the book, and every
    openHelpAnchor call on it finds nothing."""
    scratch = localized + ".index"
    os.makedirs(scratch, exist_ok=True)
    for kind, name in (("corespotlight", CS_INDEX), ("lsm", LSM_INDEX)):
        written = os.path.join(scratch, name)
        run_hiutil(runner, [HIUTIL, "-I", kind, "-C", "-a", "-s", "en", "-f", written, localized])
        if not os.path.isfile(written) or os.path.getsize(written) == 0:
            raise BookError("hiutil wrote no {} index".format(kind), EXIT_INDEX)
    listing = run_hiutil(
        runner, [HIUTIL, "-I", "corespotlight", "-F", "-f", os.path.join(scratch, CS_INDEX)]
    )
    # A list comprehension of the keys whose page-and-anchor line the listing lacks.
    missing = [
        key
        for key in keys
        if "/{0}/{1}.html#{1}".format(WALKTHROUGH_DIRECTORY, key) not in listing.split()
    ]
    if missing:
        raise BookError("the index has no anchor for: {}".format(", ".join(missing)), EXIT_INDEX)
    for name in (CS_INDEX, LSM_INDEX):
        os.replace(os.path.join(scratch, name), os.path.join(localized, name))
    os.rmdir(scratch)


def run_hiutil(runner: Runner, argv: List[str]) -> str:
    try:
        result = runner(argv, capture_output=True, text=True, timeout=HIUTIL_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BookError("{} could not run: {}".format(HIUTIL, error), EXIT_INDEX) from error
    if result.returncode != 0:
        raise BookError(
            "{} exited {}: {}".format(
                " ".join(argv[:3]), result.returncode, (result.stderr or "").strip()
            ),
            EXIT_INDEX,
        )
    return result.stdout or ""


def replace_book(partial: str, output: str) -> None:
    """`output` is gone or this book, which `refuse_other_bundle` established before writing."""
    shutil.rmtree(output, ignore_errors=True)
    os.replace(partial, output)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
