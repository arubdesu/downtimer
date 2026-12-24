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
}
