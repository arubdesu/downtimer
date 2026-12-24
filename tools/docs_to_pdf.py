#!/usr/bin/env managed_python3
"""Export a Markdown document to a PDF with a linked contents page and a bookmark outline.

Nothing new is installed: `markdown` from the venv makes the HTML, AppKit's text system renders
it to PDF (the engine Preview and TextEdit print with), and PDFKit adds what that render cannot
contain - an outline entry per heading, which Preview shows as bookmarks, and a link from each
contents line to its page. Both run under `osascript -l JavaScript`, so nothing is compiled.

    .venv/bin/python tools/docs_to_pdf.py docs/common-downtime-tasks.md
"""

import argparse
import datetime
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from typing import List, Tuple

import markdown  # pyright: ignore[reportMissingImports]  # the venv's, not the system's

DEFAULT_OUTPUT_DIR = "build"
# Headings that get a contents line and a bookmark. `#` is the title, so it gets neither.
OUTLINE_LEVELS = (2, 3)
PAGE_WIDTH, PAGE_HEIGHT = 612, 792
MARGIN_SIDE, MARGIN_TOP = 60, 54
OSASCRIPT = "/usr/bin/osascript"
OSASCRIPT_TIMEOUT = 300
STYLE = """
body { font-family: -apple-system, 'Helvetica Neue', sans-serif; font-size: 10.5pt;
       line-height: 1.4; color: #1d1d1f; }
h1 { font-size: 22pt; margin: 0 0 8pt 0; }
h2 { font-size: 15pt; margin: 16pt 0 6pt 0; }
h3 { font-size: 12pt; margin: 12pt 0 4pt 0; }
p, li { margin: 0 0 5pt 0; }
a { color: #0060c0; }
code, pre { font-family: Menlo, monospace; font-size: 9pt; }
pre { background: #f2f2f4; padding: 6pt; }
table { border-collapse: collapse; } td, th { border: 1px solid #c8c8cc; padding: 3pt 5pt; }
.contents p { margin: 0 0 2pt 0; } .contents .level3 { margin-left: 16pt; }
"""
# Renders the HTML to a PDF, locates the headings with PDFKit, then redraws it with CoreGraphics
# adding the outline, the contents links and the web links. argv: html, pdf, JSON [[level, text]].
RENDER_SCRIPT = r"""
ObjC.import('AppKit'); ObjC.import('Quartz'); ObjC.import('CoreGraphics');
function run(argv) {
  const htmlPath = argv[0], pdfPath = argv[1], headings = JSON.parse(argv[2]);
  const renderedPath = pdfPath + '.render.pdf';
  const data = $.NSData.dataWithContentsOfFile(htmlPath);
  const options = $({NSDocumentType: $.NSHTMLTextDocumentType,
                     NSCharacterEncoding: $.NSUTF8StringEncoding});
  const text = $.NSAttributedString.alloc.initWithHTMLOptionsDocumentAttributes(
    data, options, null);
  const info = $.NSPrintInfo.sharedPrintInfo.copy;
  info.paperSize = $.NSMakeSize(%W%, %H%);
  info.topMargin = %T%; info.bottomMargin = %T%; info.leftMargin = %S%; info.rightMargin = %S%;
  info.horizontalPagination = $.NSPrintingPaginationModeFit;
  info.verticalPagination = $.NSPrintingPaginationModeAutomatic;
  info.jobDisposition = $.NSPrintSaveJob;
  info.dictionary.setObjectForKey($.NSURL.fileURLWithPath(renderedPath), $.NSPrintJobSavingURL);
  const width = %W% - 2 * %S%;
  const view = $.NSTextView.alloc.initWithFrame($.NSMakeRect(0, 0, width, %H%));
  view.textStorage.setAttributedString(text);
  view.verticallyResizable = true;
  view.textContainer.containerSize = $.NSMakeSize(width, 1e7);
  view.layoutManager.ensureLayoutForTextContainer(view.textContainer);
  view.sizeToFit;
  const op = $.NSPrintOperation.printOperationWithViewPrintInfo(view, info);
  op.showsPrintPanel = false; op.showsProgressPanel = false;
  if (!op.runOperation) { return 'render failed'; }

  // PDFKit finds where each heading and its contents line landed, and the web links the render
  // made. Its own outline does not survive writeToFile here, so CoreGraphics writes the result:
  // every page redrawn, with named destinations, links and CGPDFContextSetOutline.
  const kit = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(renderedPath));
  const places = [];
  for (let index = 0; index < headings.length; index++) {
    const label = headings[index][1];
    // The first match is the contents line, the last the heading itself. A label long enough to
    // wrap - in the body, the contents or both - fails a whole-text search there, so its first
    // five words are searched instead when the whole text does not match twice.
    let found = kit.findStringWithOptions(label, $.NSLiteralSearch);
    if (Number(found.count) < 2) {
      const words = label.split(' ').slice(0, 5).join(' ');
      const lead = kit.findStringWithOptions(words, $.NSLiteralSearch);
      if (Number(lead.count) >= Number(found.count)) { found = lead; }
    }
    if (Number(found.count) < 1) { continue; }
    const heading = found.objectAtIndex(Number(found.count) - 1);
    const page = heading.pages.objectAtIndex(0);
    const box = heading.boundsForPage(page);
    const place = {level: headings[index][0], label: label, name: 'h' + index,
                   page: Number(kit.indexForPage(page)) + 1, x: 0,
                   y: box.origin.y + box.size.height + 12};
    if (Number(found.count) > 1) {
      const line = found.objectAtIndex(0);
      const linePage = line.pages.objectAtIndex(0);
      place.linkPage = Number(kit.indexForPage(linePage)) + 1;
      place.link = line.boundsForPage(linePage);
    }
    places.push(place);
  }
  const urls = [];
  for (let index = 0; index < Number(kit.pageCount); index++) {
    const annotations = kit.pageAtIndex(index).annotations;
    for (let each = 0; each < annotations.count; each++) {
      const annotation = annotations.objectAtIndex(each);
      if (!annotation.URL.isNil()) {
        urls.push({page: index + 1, url: annotation.URL, rect: annotation.bounds});
      }
    }
  }
  const source = $.CGPDFDocumentCreateWithURL($.NSURL.fileURLWithPath(renderedPath));
  const context = $.CGPDFContextCreateWithURL($.NSURL.fileURLWithPath(pdfPath), null, null);
  const pages = $.CGPDFDocumentGetNumberOfPages(source);
  for (let number = 1; number <= pages; number++) {
    $.CGPDFContextBeginPage(context, null);
    $.CGContextDrawPDFPage(context, $.CGPDFDocumentGetPage(source, number));
    for (const place of places) {
      if (place.page === number) {
        const point = $.CGPointMake(place.x, place.y);
        $.CGPDFContextAddDestinationAtPoint(context, $(place.name), point);
      }
      if (place.linkPage === number) {
        $.CGPDFContextSetDestinationForRect(context, $(place.name), place.link);
      }
    }
    for (const link of urls) {
      if (link.page === number) { $.CGPDFContextSetURLForRect(context, link.url, link.rect); }
    }
    $.CGPDFContextEndPage(context);
  }
  // Keys as literal strings: the bridged kCGPDFOutline* constants arrive as pointer references.
  // The root has only Children, as CGPDFDocument.h requires; each entry Title and Destination.
  // NSMutableArray rather than a converted JavaScript array: CoreGraphics read a converted one's
  // first child as nil ("object cannot be nil (key: /First)").
  const entry = (place, children) => {
    const node = $.NSMutableDictionary.dictionary;
    node.setObjectForKey($(place.label), $('Title'));
    node.setObjectForKey($(place.page), $('Destination'));
    if (children.count > 0) { node.setObjectForKey(children, $('Children')); }
    return node;
  };
  const top = $.NSMutableArray.array;
  let group = null, members = $.NSMutableArray.array;
  const flush = () => { if (group) { top.addObject(entry(group, members)); } };
  for (const place of places) {
    if (place.level === %FIRST%) { flush(); group = place; members = $.NSMutableArray.array; }
    else if (group) { members.addObject(entry(place, $.NSMutableArray.array)); }
    else { top.addObject(entry(place, $.NSMutableArray.array)); }
  }
  flush();
  const outline = $.NSDictionary.dictionaryWithObjectForKey(top, $('Children'));
  $.CGPDFContextSetOutline(context, outline);
  $.CGPDFContextClose(context);
  $.NSFileManager.defaultManager.removeItemAtPathError($(renderedPath), null);
  const linked = places.filter((place) => place.link).length;
  return 'pages=' + pages + ' bookmarks=' + places.length + ' links=' + linked
    + ' web links=' + urls.length;
}
"""


def main() -> int:
    started = datetime.datetime.now(datetime.timezone.utc)
    print("{} exporting".format(started.strftime("%Y-%m-%dT%H:%M:%SZ")))
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("source", help="Markdown file to export")
    parser.add_argument("--output", default="", help="PDF path; default build/<name>.pdf")
    arguments = parser.parse_args()

    with open(arguments.source, encoding="utf-8") as handle:
        source_text = handle.read()
    headings = outline_headings(source_text)
    body = markdown.markdown(source_text, extensions=["extra", "sane_lists"])
    # Inline styles, because AppKit's HTML import ignores class selectors, and em spaces for the
    # indent, because it ignores margins too. Sections bold, tasks indented, both in link blue.
    contents = "".join(
        '<p style="margin: 0 0 2pt 0; color: #0060c0;{}">{}{}</p>'.format(
            " font-weight: bold;" if level == OUTLINE_LEVELS[0] else "",
            "" if level == OUTLINE_LEVELS[0] else "&emsp;&emsp;",
            html.escape(label),
        )
        for level, label in headings
    )
    title, _, rest = body.partition("</h1>")
    page = (
        "<html><head><meta charset='utf-8'><style>{}</style></head><body>{}</h1>"
        "<h2>Contents</h2><div class='contents'>{}</div>{}</body></html>".format(
            STYLE, title, contents, rest
        )
    )
    output = arguments.output or os.path.join(
        DEFAULT_OUTPUT_DIR, os.path.splitext(os.path.basename(arguments.source))[0] + ".pdf"
    )
    os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)

    scratch = tempfile.mkdtemp(prefix="docs-to-pdf-")
    html_path = os.path.join(scratch, "document.html")
    script_path = os.path.join(scratch, "render.js")
    with open(html_path, "w", encoding="utf-8") as handle:
        handle.write(page)
    with open(script_path, "w", encoding="utf-8") as handle:
        handle.write(render_script())
    result = subprocess.run(
        [
            OSASCRIPT,
            "-l",
            "JavaScript",
            script_path,
            html_path,
            os.path.abspath(output),
            json.dumps(headings),
        ],
        capture_output=True,
        text=True,
        timeout=OSASCRIPT_TIMEOUT,
        check=False,
    )
    for leftover in (html_path, script_path):
        os.unlink(leftover)
    os.rmdir(scratch)
    finished = datetime.datetime.now(datetime.timezone.utc)
    if result.returncode != 0 or "failed" in result.stdout:
        print(
            "{} failed: {}".format(
                finished.strftime("%Y-%m-%dT%H:%M:%SZ"), (result.stderr or result.stdout).strip()
            ),
            file=sys.stderr,
        )
        return 1
    print(
        "{} wrote {} ({}) in {:.1f}s".format(
            finished.strftime("%Y-%m-%dT%H:%M:%SZ"),
            output,
            result.stdout.strip(),
            (finished - started).total_seconds(),
        )
    )
    return 0


def outline_headings(source_text: str) -> List[Tuple[int, str]]:
    """(level, text) for each outline heading, as it will read in the PDF: inline markup removed."""
    found: List[Tuple[int, str]] = []
    in_fence = False
    for line in source_text.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        match = re.match(r"^(#{2,3}) (.+?)\s*$", line)
        if in_fence or not match or len(match.group(1)) not in OUTLINE_LEVELS:
            continue
        # Backticks, emphasis markers and link targets do not survive rendering, so they are not
        # searched. Underscores stay: `app_dirs` renders with its underscore.
        label = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", match.group(2))
        # A lambda picking whichever emphasis group matched, `**bold**` or `*italic*`.
        label = re.sub(
            r"\*\*(.+?)\*\*|\*(.+?)\*", lambda found: found.group(1) or found.group(2), label
        )
        found.append((len(match.group(1)), label.replace("`", "")))
    return found


def render_script() -> str:
    """RENDER_SCRIPT with the page geometry filled in."""
    replacements = {
        "%W%": str(PAGE_WIDTH),
        "%H%": str(PAGE_HEIGHT),
        "%T%": str(MARGIN_TOP),
        "%S%": str(MARGIN_SIDE),
        "%FIRST%": str(OUTLINE_LEVELS[0]),
    }
    script = RENDER_SCRIPT
    for placeholder, value in replacements.items():
        script = script.replace(placeholder, value)
    return script


if __name__ == "__main__":
    sys.exit(main())
