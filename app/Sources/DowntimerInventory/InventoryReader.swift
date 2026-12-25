import Foundation

/// munki's catalog, read where Python would need a heuristic or a round trip to reach it.
///
/// Only what a daemon reader consumes: `munki_managed.catalog_via_helper` reads `catalog` and
/// `errors`, and nothing else. Running applications are not reported: `app_usage` asks osquery's
/// `processes`, because `NSWorkspace` does not list a daemon that is not registered with Launch
/// Services, so a list from here would have no reader (decision *Where the Swift/Python line
/// should fall*).
struct Inventory: Encodable {
    let catalog: [CatalogItem]
    let errors: [String]
}

/// One munki pkginfo, reduced to the fields the exemption index needs.
struct CatalogItem: Encodable {
    let name: String
    let displayName: String
    /// Every path the item declares, unfiltered. Truncating to the enclosing `.app` stays on the
    /// Python side, so the rule and its reasoning live in one place.
    let declaredPaths: [String]
    /// The package ids in the pkginfo's `receipts` list. A payload pkg with no app is matched to
    /// what munki enforces through these and nothing else: `python_recommended_signed` is
    /// `io.macadmins.python.recommended` in the receipt database. Always present, even empty, so
    /// the daemon can tell this build's answer from an older helper that never reported it.
    let receiptIDs: [String]
}

enum InventoryReader {
    /// The document the daemon reads, one line of sorted-key JSON.
    static func encoded(_ inventory: Inventory) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return try encoder.encode(inventory)
    }

    /// Every pkginfo in every catalog under `directory`, or [] with the reason in `errors`.
    ///
    /// A catalog is a top-level *array* of dictionaries. `PropertyListSerialization` reads that
    /// shape natively, which is the whole reason this is worth moving: osquery's `plist` table
    /// flattens an array and drops the index, so `name` and `installs/0/path` come back with
    /// nothing tying them to the same entry.
    static func catalogItems(directory: String, errors: inout [String]) -> [CatalogItem] {
        let manager = FileManager.default
        guard let names = try? manager.contentsOfDirectory(atPath: directory) else {
            errors.append("catalog directory unreadable: \(directory)")
            return []
        }
        var items: [CatalogItem] = []
        // Finder's `.DS_Store` and other dot files are not catalogs, and munki writes none; read
        // as one, each would be an error, which makes the daemon fall back to plistlib. Anything
        // that is not a regular file, such as a stray folder, is skipped the same way, as
        // `munki_managed.load_catalogs` skips it.
        for name in names.sorted() where !name.hasPrefix(".") {
            let path = (directory as NSString).appendingPathComponent(name)
            // `stat`, which follows a link: absent (a dangling link) is skipped, any other
            // failed lookup, such as a link into a folder this user cannot enter, is an error,
            // since it is not known to be a non-file; anything but a regular file is skipped.
            var status = stat()
            if stat(path, &status) != 0 {
                if errno == ENOENT || errno == ENOTDIR { continue }
                errors.append("catalog unreadable: \(name)")
                continue
            }
            guard status.st_mode & S_IFMT == S_IFREG else { continue }
            guard let data = manager.contents(atPath: path) else {
                errors.append("catalog unreadable: \(name)")
                continue
            }
            guard
                let parsed = try? PropertyListSerialization.propertyList(
                    from: data, options: [], format: nil
                ),
                let entries = parsed as? [[String: Any]]
            else {
                // Not an array of dictionaries, so not a catalog. Skipped rather than fatal: a
                // stray file in that directory must not cost the exemption every real one.
                errors.append("catalog not an array of pkginfo: \(name)")
                continue
            }
            for entry in entries {
                let item = entry["name"] as? String ?? ""
                let (ids, malformed) = receiptIDs(in: entry)
                if malformed > 0 {
                    // Its valid ids are kept; the error makes the daemon read the catalogs
                    // again, and a read with a receipt it cannot use is not complete.
                    errors.append("catalog \(name): \(item) has \(malformed) malformed receipts")
                }
                items.append(
                    CatalogItem(
                        name: item,
                        displayName: entry["display_name"] as? String ?? "",
                        declaredPaths: declaredPaths(in: entry),
                        receiptIDs: ids
                    )
                )
            }
        }
        return items
    }

    /// Every non-empty `packageid` in the pkginfo's `receipts` list, and how many entries were
    /// malformed: not a dictionary, or without a non-empty string `packageid`, or a `receipts`
    /// that is not a list. Read one by one, because a cast of the whole list fails on one stray
    /// entry and would drop every valid id beside it with no error.
    static func receiptIDs(in entry: [String: Any]) -> (ids: [String], malformed: Int) {
        guard let listed = entry["receipts"] else { return ([], 0) }
        guard let receipts = listed as? [Any] else { return ([], 1) }
        var ids: [String] = []
        var malformed = 0
        for receipt in receipts {
            if let fields = receipt as? [String: Any],
                let packageID = fields["packageid"] as? String, !packageID.isEmpty
            {
                ids.append(packageID)
            } else {
                malformed += 1
            }
        }
        return (ids, malformed)
    }

    /// Both delivery mechanisms a pkginfo can use to say where something lands.
    private static func declaredPaths(in entry: [String: Any]) -> [String] {
        var paths: [String] = []
        for install in entry["installs"] as? [[String: Any]] ?? [] {
            if let path = install["path"] as? String, !path.isEmpty {
                paths.append(path)
            }
        }
        for copied in entry["items_to_copy"] as? [[String: Any]] ?? [] {
            let destination = copied["destination_path"] as? String ?? ""
            let leaf = (copied["destination_item"] as? String)
                ?? (copied["source_item"] as? String)
                ?? ""
            guard !leaf.isEmpty else { continue }
            let name = (leaf as NSString).lastPathComponent
            paths.append((destination as NSString).appendingPathComponent(name))
        }
        return paths
    }
}
