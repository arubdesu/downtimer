import AppKit
import SwiftUI
import XCTest
@testable import Downtimer

/// Settings opens at a width where Repositories shows every column at its ideal width, so the
/// table needs no horizontal scroller to reach *Local work*.
@MainActor
final class RepositoriesColumnsFitTests: XCTestCase {
    func testEveryColumnFitsAtSettingsDefaultWidth() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-columns-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let url = directory.appendingPathComponent("git-repos.json")
        try Data(LayoutFixtures.gitRepos.utf8).write(to: url)
        let model = RepositoriesModel(environment: RepositoriesModel.Environment(
            defaults: LayoutPreferences(), home: "/Users/me", reportURL: url,
            configURL: directory.appendingPathComponent("none.json"), findings: { nil },
            locateDaemon: { nil }, startRecheck: { _, _, _, _ in }, log: { _ in },
            copyToPasteboard: { _ in }
        ))
        model.show(.list)
        let size = SettingsWindow.tabContentSize(for: SettingsWindow.contentSize)
        let host = NSHostingView(rootView: RepositoriesView(model: model))
        let window = NSWindow(
            contentRect: NSRect(origin: .zero, size: size), styleMask: [.titled],
            backing: .buffered, defer: false
        )
        window.contentView = host
        host.frame = NSRect(origin: .zero, size: size)
        for _ in 0..<5 {
            host.layoutSubtreeIfNeeded()
            RunLoop.current.run(until: Date().addingTimeInterval(0.05))
        }
        func find(_ view: NSView) -> NSTableView? {
            (view as? NSTableView) ?? view.subviews.lazy.compactMap(find).first
        }
        let table = try XCTUnwrap(find(host))
        // reduce sums each column's width and the spacing after it.
        let needed = table.tableColumns.reduce(0) { $0 + $1.width + table.intercellSpacing.width }
        let visible = try XCTUnwrap(table.enclosingScrollView).contentSize.width
        XCTAssertLessThanOrEqual(needed, visible + 0.5, "columns need \(needed)pt in \(visible)pt")
    }
}
