#!/usr/bin/env managed_python3
"""Render the documents the splash page links into site/, as pages the site serves itself.

The site serves its own copy of each document it links, so a visitor reads it without leaving
the page or depending on GitHub's rendering. Each document in SITE_PAGES is rendered into site/
with the Help book's renderer (tools/help_book.py): it is standard library only, so
tests/test_site.py can regenerate every page under managed_python3 and fail when one differs
from its source, and it keeps a fenced command inside a numbered step inside that step, which
Python-Markdown does not. A relative link to a document the site does not serve renders as its text.

    tools/site_pages.py            # write every page
    tools/site_pages.py --check    # exit 1, naming the page, if any differs from its source
"""

import argparse
import datetime
import html
import os
import sys
from typing import Dict, List, Sequence

import help_book

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE_DIRECTORY = "site"
STYLESHEET = "style.css"
HOME_PAGE = "index.html"
# Each rendered page by its source document; a link between two of them points at the page.
SITE_PAGES = ((os.path.join("docs", "getting-started.md"), "getting-started.html"),)
# The same policy as index.html's, so a rendered page can load nothing index.html cannot.
CONTENT_SECURITY_POLICY = "default-src 'self'; img-src 'self'; style-src 'self'"
EXIT_STALE = 1


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--root", default=REPO_ROOT, help="the checkout whose docs are read")
    parser.add_argument(
        "--check", action="store_true", help="write nothing; exit 1 if a page is stale"
    )
    arguments = parser.parse_args(argv)
    pages = render_pages(arguments.root)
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
        title = help_book.plain_text(markdown.split("\n", 1)[0].lstrip("#").strip())
        body = help_book.render_markdown(markdown, links, 0)
        pages[os.path.join(SITE_DIRECTORY, page)] = page_html(title, body, document)
    return pages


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
        '<link rel="stylesheet" href="{style}">\n</head>\n<body class="document">\n'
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
        body=body,
        document=html.escape(document),
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
