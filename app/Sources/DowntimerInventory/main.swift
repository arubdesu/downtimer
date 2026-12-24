import Foundation

/// Emits munki's catalog as one JSON document: `catalog` and `errors`, the two keys
/// `munki_managed.catalog_via_helper` reads.
///
/// One argument, the munki catalog directory, because it is configurable on the daemon side and
/// this must not keep a second copy of that default. Passing "" skips the catalog read.
///
/// A catalog file or directory that cannot be read is reported in `errors` rather than as a
/// non-zero exit, so one stray file does not cost the daemon every catalog that did read. No rows
/// beside an error is a failed read to the daemon, which then falls back to plistlib.
///
/// `--network-path` instead prints only the current network path (`NetworkPathReader`), for the
/// daemon's download gate: whether macOS reports the connection as expensive or constrained, and
/// whether Low Power Mode is on (`low_power`, T8).
/// `--nvm-mirror-credential` prints the nvm mirror's credential from the login keychain
/// (`KeychainCredential`), for the daemon's index fetch and nothing else.
if CommandLine.arguments.count > 1, CommandLine.arguments[1] == "--nvm-mirror-credential" {
    KeychainCredential.run()
}

if CommandLine.arguments.count > 1, CommandLine.arguments[1] == "--network-path" {
    do {
        FileHandle.standardOutput.write(try NetworkPathReader.encoded(
            NetworkPathReader.current().withLowPower()
        ))
        FileHandle.standardOutput.write(Data("\n".utf8))
        exit(0)
    } catch {
        FileHandle.standardError.write(Data("downtimer-inventory: \(error)\n".utf8))
        exit(74)  // EX_IOERR: as below
    }
}

let catalogDirectory = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : ""
var errors: [String] = []
let catalog = catalogDirectory.isEmpty
    ? []
    : InventoryReader.catalogItems(directory: catalogDirectory, errors: &errors)

let inventory = Inventory(catalog: catalog, errors: errors)

do {
    FileHandle.standardOutput.write(try InventoryReader.encoded(inventory))
    FileHandle.standardOutput.write(Data("\n".utf8))
} catch {
    FileHandle.standardError.write(Data("downtimer-inventory: \(error)\n".utf8))
    exit(74)  // EX_IOERR: we read the state but could not hand it back
}
