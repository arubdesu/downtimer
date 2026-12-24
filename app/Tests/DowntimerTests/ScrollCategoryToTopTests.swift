import AppKit
import XCTest

@testable import Downtimer

/// Landing on a row from the menu puts its category at the top of the outline, below the column
/// header, so the rows under it are in view. `scrollRowToVisible` alone left the category on
/// the bottom edge with its one detail row out of sight.
@MainActor
final class ScrollCategoryToTopTests: XCTestCase {
    /// Forty categories of one child each, every one expanded.
    private final class Source: NSObject, NSOutlineViewDataSource, NSOutlineViewDelegate {
        let categories = (0..<40).map { "category \($0)" }

        func outlineView(_ outlineView: NSOutlineView, numberOfChildrenOfItem item: Any?) -> Int {
            item == nil ? categories.count : (isCategory(item) ? 1 : 0)
        }

        func outlineView(_ outlineView: NSOutlineView, child index: Int, ofItem item: Any?) -> Any {
            guard let category = item as? String else { return categories[index] }
            return "\(category) detail"
        }

        func outlineView(_ outlineView: NSOutlineView, isItemExpandable item: Any) -> Bool {
            isCategory(item)
        }

        func outlineView(
            _ outlineView: NSOutlineView, viewFor tableColumn: NSTableColumn?, item: Any
        ) -> NSView? {
            NSTextField(labelWithString: item as? String ?? "")
        }

        private func isCategory(_ item: Any?) -> Bool {
            (item as? String).map(categories.contains) ?? false
        }
    }

    private func outline(_ source: Source) -> NSOutlineView {
        let table = NSOutlineView()
        let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("needs"))
        column.title = "Needs fixing"
        table.addTableColumn(column)
        table.outlineTableColumn = column
        table.rowHeight = 20
        table.dataSource = source
        table.delegate = source
        let scroll = NSScrollView(frame: NSRect(x: 0, y: 0, width: 400, height: 200))
        scroll.documentView = table
        scroll.hasVerticalScroller = true
        table.reloadData()
        table.expandItem(nil, expandChildren: true)
        scroll.layoutSubtreeIfNeeded()
        return table
    }

    /// The rows wholly inside the visible part of the outline, below the column header.
    private func visibleRows(_ table: NSOutlineView) -> ClosedRange<Int> {
        let clip = table.enclosingScrollView!.contentView
        var visible = clip.documentVisibleRect
        visible.origin.y += clip.contentInsets.top
        visible.size.height -= clip.contentInsets.top
        let rows = (0..<table.numberOfRows).filter { visible.contains(table.rect(ofRow: $0)) }
        return rows.first!...rows.last!
    }

    func testACategoryLandsAtTheTopWithItsDetailInView() {
        let source = Source()
        let table = outline(source)
        let category = table.row(forItem: "category 20")
        ResolutionWindow.scrollCategoryToTop(of: category, in: table)
        let rows = visibleRows(table)
        XCTAssertEqual(rows.lowerBound, category, "category is the first row under the header")
        XCTAssertTrue(rows.contains(category + 1), "its detail row is in view")
    }

    func testADetailRowLandsWithItsCategoryAtTheTop() {
        let source = Source()
        let table = outline(source)
        let detail = table.row(forItem: "category 20") + 1
        ResolutionWindow.scrollCategoryToTop(of: detail, in: table)
        XCTAssertEqual(visibleRows(table).lowerBound, detail - 1)
    }

    /// The last category cannot reach the top: the scroll stops at the end rather than past it.
    func testTheLastCategoryStopsAtTheEndOfTheRange() {
        let source = Source()
        let table = outline(source)
        let last = table.row(forItem: "category 39")
        ResolutionWindow.scrollCategoryToTop(of: last, in: table)
        let rows = visibleRows(table)
        XCTAssertEqual(rows.upperBound, table.numberOfRows - 1)
        XCTAssertTrue(rows.contains(last))
    }

    /// What the window did before: the category shows, on the bottom edge, and its detail does not.
    func testScrollRowToVisibleAloneLeavesTheDetailOutOfView() {
        let source = Source()
        let table = outline(source)
        let category = table.row(forItem: "category 20")
        table.scrollRowToVisible(category)
        let rows = visibleRows(table)
        XCTAssertTrue(rows.contains(category))
        XCTAssertFalse(rows.contains(category + 1))
    }
}
