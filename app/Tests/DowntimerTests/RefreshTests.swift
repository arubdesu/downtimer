import AppKit
import XCTest
@testable import Downtimer

/// The poll and the directory watcher call `refreshIfVisible` far more often than the report
/// changes. A rebuild for an unchanged report flashes the scroller and, on screen, left every
/// rebuild's row views with AppKit: 31,000 of them and 4 GB after days with the window open.
@MainActor
final class RefreshTests: XCTestCase {
    private var directory: URL!
    private var reportURL: URL { directory.appendingPathComponent("resolutions.json") }

    override func setUp() {
        super.setUp()
        directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-refresh-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    }

    override func tearDown() {
        try? FileManager.default.removeItem(at: directory)
        super.tearDown()
    }

    /// A report with one finding, titled so two reports differ by their bytes.
    private func writeReport(title: String, schema: Int = 2) {
        let json = """
        {"schema":\(schema),"generated_utc":"2026-11-24T00:00:00Z","resolutions":[
         {"category":"git-repos","title":"\(title)","detail":"","count":1,"command":"",
          "command_note":"","spends_credentials":false,"privileged":false,"tier":1,
          "light":"git","blocks_light":true,
          "items":[{"name":"one","path":"/Users/me/src/one","command":""}]}]}
        """
        try? Data(json.utf8).write(to: reportURL)
    }

    /// How many times the window read the report, through the reader it was handed.
    private var reads = 0
    private var content: NSView?

    /// The stamp the window is handed; nil asks the file itself, as the app does.
    private var heldStamp: ReportStamp?
    /// Set to make the next read fail, as a read racing a permission change can.
    private var failNextRead = false

    private func window(showing: Bool) -> ResolutionWindow {
        let window = ResolutionWindow(
            config: { AppConfig() }, reportURL: reportURL, isShowing: { showing },
            read: { [unowned self] url in
                self.reads += 1
                if self.failNextRead {
                    self.failNextRead = false
                    return nil
                }
                return try? Data(contentsOf: url)
            },
            stat: { [unowned self] url in self.heldStamp ?? ReportStamp(of: url) },
            preferences: LayoutPreferences()
        )
        // Builds the outline the refresh reloads, without reading the support directory.
        content = window.contentView(showing: LayoutFixtures.resolutionReport())
        return window
    }

    private func views<Kind: NSView>(_ kind: Kind.Type, in root: NSView?) -> [Kind] {
        guard let root else { return [] }
        // Depth first over the whole hierarchy, keeping the views of the asked-for kind.
        return root.subviews.flatMap { [$0 as? Kind].compactMap { $0 } + views(kind, in: $0) }
    }

    private var outline: NSOutlineView? { views(NSOutlineView.self, in: content).first }
    private var recheck: NSButton? {
        views(NSButton.self, in: content).first { $0.title == "Re-check This" }
    }
    private var labels: [String] { views(NSTextField.self, in: content).map(\.stringValue) }

    func testAnUnchangedReportIsNotRebuilt() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        shown.refreshIfVisible()
        XCTAssertEqual(shown.rebuildCount, 1, "the first refresh reads the file the build did not")
        for _ in 0..<5 {
            shown.refreshIfVisible()
        }
        XCTAssertEqual(shown.rebuildCount, 1, "five refreshes of the same bytes rebuilt")
        // Rewritten with the same bytes, as an atomic replace of an unchanged report is.
        writeReport(title: "1 repo(s) have uncommitted changes")
        shown.refreshIfVisible()
        XCTAssertEqual(shown.rebuildCount, 1, "a rewrite with the same bytes rebuilt")
    }

    func testAChangedReportIsRebuiltOnce() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        shown.refreshIfVisible()
        writeReport(title: "2 repo(s) have uncommitted changes")
        shown.refreshIfVisible()
        shown.refreshIfVisible()
        XCTAssertEqual(shown.rebuildCount, 2)
    }

    /// The line above the outline counts the report drawn, not the one the window opened on.
    func testTheHeaderCountFollowsEveryRebuild() {
        func finding(_ category: String) -> String {
            """
            {"category":"\(category)","title":"1 thing","detail":"","count":1,"command":"",
             "command_note":"","spends_credentials":false,"privileged":false,"tier":1,
             "light":"git","blocks_light":true,
             "items":[{"name":"one","path":"/Users/me/src/\(category)","command":""}]}
            """
        }
        func write(_ categories: [String]) {
            let rows = categories.map(finding).joined(separator: ",")
            let json = """
            {"schema":2,"generated_utc":"2026-11-24T00:00:00Z","resolutions":[\(rows)]}
            """
            try? Data(json.utf8).write(to: reportURL)
        }
        write(["git-repos", "duplicate-recipe-repos"])
        let shown = window(showing: true)
        shown.refreshIfVisible()
        XCTAssertTrue(labels.contains { $0.hasPrefix("2 categories with something to close") },
                      labels.joined(separator: " | "))
        write(["git-repos"])
        shown.refreshIfVisible()
        XCTAssertTrue(labels.contains { $0.hasPrefix("1 category with something to close") },
                      labels.joined(separator: " | "))
    }

    /// A finding that lost one of its items is still listed, so only the item is struck through.
    func testACountChangeStrikesThroughTheClosedItemAndNotTheFinding() {
        func write(_ names: [String]) {
            let items = names.map {
                "{\"name\":\"\($0)\",\"path\":\"/Users/me/src/\($0)\",\"command\":\"\"}"
            }.joined(separator: ",")
            let json = """
            {"schema":2,"generated_utc":"2026-11-24T00:00:00Z","resolutions":[
             {"category":"git-repos","title":"\(names.count) repo(s) have uncommitted changes",
              "detail":"","count":\(names.count),"command":"","command_note":"",
              "spends_credentials":false,"privileged":false,"tier":1,"light":"git",
              "blocks_light":true,"items":[\(items)]}]}
            """
            try? Data(json.utf8).write(to: reportURL)
        }
        // The struck-through rows are the last top-level rows, after the lights.
        func struck() -> [String] {
            guard let outline else { return [] }
            return (0..<outline.numberOfRows).compactMap { row -> String? in
                guard outline.level(forRow: row) == 0,
                      let view = outline.view(atColumn: 0, row: row, makeIfNecessary: true),
                      let field = view as? NSTextField ?? views(NSTextField.self, in: view).first,
                      field.attributedStringValue.length > 0,
                      field.attributedStringValue.attribute(
                          .strikethroughStyle, at: 0, effectiveRange: nil
                      ) != nil
                else { return nil }
                return field.stringValue
            }
        }
        write(["one", "two"])
        let shown = window(showing: true)
        // The first refresh replaces the layout fixture the window was built on, whose rows are
        // then history of their own; only what the second refresh adds is this test's.
        shown.refreshIfVisible()
        let fixture = struck()
        write(["one"])
        shown.refreshIfVisible()
        XCTAssertEqual(Array(struck().dropFirst(fixture.count)), ["two"])
        XCTAssertEqual(Array(struck().prefix(fixture.count)), fixture)
    }

    func testAChangedReportIsReadOnce() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        shown.refreshIfVisible()
        reads = 0
        writeReport(title: "2 repo(s) have uncommitted changes")
        shown.refreshIfVisible()
        XCTAssertEqual(shown.rebuildCount, 2)
        XCTAssertEqual(reads, 1, "the bytes compared are the bytes decoded")
    }

    func testAnUnreadableReportClearsTheRowsSaysSoAndDisablesReCheck() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        shown.refreshIfVisible()
        guard let outline, let recheck else { return XCTFail("the window has no outline") }
        // Any row a re-check applies to.
        let selectable = (0..<outline.numberOfRows).first { row in
            outline.selectRowIndexes(IndexSet(integer: row), byExtendingSelection: false)
            return recheck.isEnabled
        }
        XCTAssertNotNil(selectable, "a readable report offers a re-check")
        try? Data("{\"schema\":1,".utf8).write(to: reportURL)
        shown.refreshIfVisible()
        XCTAssertEqual(outline.numberOfRows, 0, "no row of a report that can no longer be read")
        XCTAssertFalse(recheck.isEnabled)
        XCTAssertTrue(recheck.toolTip?.contains("could not be read") == true, recheck.toolTip ?? "")
        XCTAssertTrue(labels.contains { $0.hasPrefix("resolutions.json could not be read") },
                      labels.joined(separator: " | "))
        writeReport(title: "2 repo(s) have uncommitted changes")
        shown.refreshIfVisible()
        XCTAssertGreaterThan(outline.numberOfRows, 0, "a readable report draws again")
        XCTAssertFalse(labels.contains { $0.hasPrefix("resolutions.json could not be read") })
    }

    /// A report of a schema this build does not read is unreadable, not empty: rows of another
    /// format must not render as this one's, and none at all must not read as good news.
    func testAReportOfAnotherSchemaIsUnreadable() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        shown.refreshIfVisible()
        XCTAssertGreaterThan(outline?.numberOfRows ?? 0, 0)
        writeReport(title: "1 repo(s) have uncommitted changes", schema: 1)
        shown.refreshIfVisible()
        XCTAssertEqual(outline?.numberOfRows, 0)
        XCTAssertTrue(labels.contains { $0.hasPrefix("resolutions.json could not be read") },
                      labels.joined(separator: " | "))
    }

    func testAnUnchangedStampSkipsTheRead() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        shown.refreshIfVisible()
        reads = 0
        for _ in 0..<5 {
            shown.refreshIfVisible()
        }
        XCTAssertEqual(reads, 0, "the poll read a file whose stamp had not moved")
        XCTAssertEqual(shown.rebuildCount, 1)
    }

    func testAMovedStampWithTheSameBytesReadsButDoesNotRebuild() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        heldStamp = ReportStamp(size: 1, modified: Date(timeIntervalSince1970: 1), fileNumber: 1)
        shown.refreshIfVisible()
        reads = 0
        heldStamp = ReportStamp(size: 1, modified: Date(timeIntervalSince1970: 2), fileNumber: 2)
        shown.refreshIfVisible()
        XCTAssertEqual(reads, 1, "a moved stamp is read")
        XCTAssertEqual(shown.rebuildCount, 1, "the bytes, not the stamp, decide a rebuild")
        shown.refreshIfVisible()
        XCTAssertEqual(reads, 1, "the stamp read with those bytes is remembered")
    }

    func testAWindowNotOnScreenIsNotRebuilt() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let hidden = window(showing: false)
        hidden.refreshIfVisible()
        XCTAssertEqual(hidden.rebuildCount, 0)
    }

    /// A read that failed proves nothing about the file, so an unmoved stamp must not keep the
    /// window on "could not be read" until the daemon happens to write again.
    func testAFailedReadIsRetriedWhileTheStampHasNotMoved() {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let shown = window(showing: true)
        heldStamp = ReportStamp(size: 1, modified: Date(timeIntervalSince1970: 1), fileNumber: 1)
        failNextRead = true
        shown.refreshIfVisible()
        reads = 0
        shown.refreshIfVisible()
        XCTAssertEqual(reads, 1, "the stamp of a failed read was trusted")
        XCTAssertEqual(shown.rebuildCount, 1, "the retried read draws the report")
    }

    /// chmod moves none of size, modification date and file number, and it decides whether the
    /// report can be read at all; the status-change time is what it moves.
    func testAPermissionChangeMovesTheStamp() throws {
        writeReport(title: "1 repo(s) have uncommitted changes")
        let before = try XCTUnwrap(ReportStamp(of: reportURL))
        try FileManager.default.setAttributes(
            [.posixPermissions: 0o000], ofItemAtPath: reportURL.path
        )
        defer {
            try? FileManager.default.setAttributes(
                [.posixPermissions: 0o644], ofItemAtPath: reportURL.path
            )
        }
        let after = try XCTUnwrap(ReportStamp(of: reportURL))
        XCTAssertEqual(before.modified, after.modified, "chmod moved the modification date")
        XCTAssertNotEqual(before, after, "a permission change left the stamp where it was")
    }
}
