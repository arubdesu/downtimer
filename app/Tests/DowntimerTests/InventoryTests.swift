import XCTest

@testable import downtimer_inventory

/// The helper's catalog document: only the keys a daemon reader consumes.
final class InventoryDocumentTests: XCTestCase {
    /// `munki_managed.catalog_via_helper` reads `catalog` and `errors` and nothing else, so a key
    /// beyond them is a reading nobody consumes, as the running-applications list was.
    func testTheDocumentCarriesOnlyTheKeysTheDaemonReads() throws {
        let item = CatalogItem(
            name: "munkitools", displayName: "Managed Software Center",
            declaredPaths: ["/Applications/Managed Software Center.app"],
            receiptIDs: ["com.googlecode.munki.core"]
        )
        let data = try InventoryReader.encoded(Inventory(catalog: [item], errors: []))
        let document = try XCTUnwrap(
            JSONSerialization.jsonObject(with: data) as? [String: Any]
        )
        XCTAssertEqual(Set(document.keys), ["catalog", "errors"])
        let rows = try XCTUnwrap(document["catalog"] as? [[String: Any]])
        XCTAssertEqual(rows.first?["receiptIDs"] as? [String], ["com.googlecode.munki.core"])
    }

    /// A Finder `.DS_Store` beside a catalog is not a catalog: reported as an error, it made
    /// the daemon distrust the whole read and fall back to plistlib on every run.
    func testADotFileIsNotReadAsACatalog() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-catalogs-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let catalog = try PropertyListSerialization.data(
            fromPropertyList: [["name": "munkitools"]], format: .xml, options: 0
        )
        try catalog.write(to: directory.appendingPathComponent("production"))
        try Data([0, 0, 0, 1, 66, 117, 100, 49]).write(
            to: directory.appendingPathComponent(".DS_Store")
        )
        var errors: [String] = []
        let items = InventoryReader.catalogItems(directory: directory.path, errors: &errors)
        XCTAssertEqual(errors, [])
        XCTAssertEqual(items.map(\.name), ["munkitools"])
    }

    /// A folder beside a catalog is not a catalog: reported as an error, it sent the daemon to
    /// plistlib, which skips it, so the two readers disagreed about the same directory.
    func testAFolderIsNotReadAsACatalog() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-catalogs-\(UUID().uuidString)")
        try FileManager.default.createDirectory(
            at: directory.appendingPathComponent("stray"), withIntermediateDirectories: true
        )
        defer { try? FileManager.default.removeItem(at: directory) }
        let catalog = try PropertyListSerialization.data(
            fromPropertyList: [["name": "munkitools"]], format: .xml, options: 0
        )
        try catalog.write(to: directory.appendingPathComponent("production"))
        var errors: [String] = []
        let items = InventoryReader.catalogItems(directory: directory.path, errors: &errors)
        XCTAssertEqual(errors, [])
        XCTAssertEqual(items.map(\.name), ["munkitools"])
    }

    /// A link into a folder this user cannot enter is not a known non-file: `fileExists` says
    /// no for it, which skipped a real catalog and read the rest as the whole set.
    func testACatalogLinkThatCannotBeFollowedIsAnError() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-catalogs-\(UUID().uuidString)")
        let directory = root.appendingPathComponent("catalogs")
        let locked = root.appendingPathComponent("locked")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: locked, withIntermediateDirectories: true)
        defer {
            try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: locked.path)
            try? FileManager.default.removeItem(at: root)
        }
        let catalog = try PropertyListSerialization.data(
            fromPropertyList: [["name": "munkitools"]], format: .xml, options: 0
        )
        try catalog.write(to: locked.appendingPathComponent("production"))
        try FileManager.default.createSymbolicLink(
            atPath: directory.appendingPathComponent("production").path,
            withDestinationPath: locked.appendingPathComponent("production").path
        )
        try FileManager.default.setAttributes([.posixPermissions: 0], ofItemAtPath: locked.path)
        var errors: [String] = []
        _ = InventoryReader.catalogItems(directory: directory.path, errors: &errors)
        XCTAssertEqual(errors, ["catalog unreadable: production"])
    }

    /// One stray entry in a `receipts` list made the whole list's cast fail, so the helper
    /// returned no ids and no error and the daemon read the catalog as complete.
    func testAMalformedReceiptKeepsTheValidIdsAndIsAnError() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("downtimer-catalogs-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let entry: [String: Any] = [
            "name": "python",
            "receipts": [["packageid": "io.macadmins.python.recommended"], "stray"],
        ]
        let catalog = try PropertyListSerialization.data(
            fromPropertyList: [entry], format: .xml, options: 0
        )
        try catalog.write(to: directory.appendingPathComponent("production"))
        var errors: [String] = []
        let items = InventoryReader.catalogItems(directory: directory.path, errors: &errors)
        XCTAssertEqual(items.map(\.receiptIDs), [["io.macadmins.python.recommended"]])
        XCTAssertEqual(errors, ["catalog production: python has 1 malformed receipts"])
        XCTAssertEqual(InventoryReader.receiptIDs(in: ["receipts": "not a list"]).malformed, 1)
        XCTAssertEqual(InventoryReader.receiptIDs(in: ["name": "none"]).malformed, 0)
    }
}
