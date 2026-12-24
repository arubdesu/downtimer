// swift-tools-version:5.9
// Tools version 5.9 keeps the default Swift 5 language mode, which is what this AppKit code
// targets; bumping to 6.0 would demand strict-concurrency annotations for no user-visible gain.
import PackageDescription

let package = Package(
    name: "Downtimer",
    // The language the String Catalog's keys are written in. SwiftPM requires it once a target
    // has localized resources, and it is the fallback for a language the catalog does not have.
    defaultLocalization: "en",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(
            name: "Downtimer",
            path: "Sources/Downtimer",
            // The String Catalog. `swift build` compiles it into `Downtimer_Downtimer.bundle`
            // (en.lproj/Localizable.stringsdict for the plural entries), which build.sh copies
            // into Contents/Resources of both apps, where `LocalizedStrings.bundle` looks first.
            resources: [.process("Resources/Localizable.xcstrings")]
        ),
        // XCTest rather than swift-testing: it ships with every toolchain, so the suite adds no
        // package dependency and needs no resolution step before it can run.
        // Signing provenance, read through the Security framework instead of osquery. A separate
        // executable rather than app code: the daemon runs on its own launchd schedule and has to
        // reach this without the menubar app running.
        .executableTarget(
            name: "downtimer-provenance",
            path: "Sources/DowntimerProvenance"
        ),
        // Local state through the frameworks that own it: PropertyListSerialization for munki's
        // catalog, whose top-level array osquery's plist table cannot represent,
        // Network.framework for the download gate's `--network-path`, and the keychain for the
        // nvm mirror's credential.
        .executableTarget(
            name: "downtimer-inventory",
            path: "Sources/DowntimerInventory"
        ),
        .testTarget(
            name: "DowntimerTests",
            dependencies: ["Downtimer", "downtimer-provenance", "downtimer-inventory"],
            path: "Tests/DowntimerTests",
            // The updater's feed and archive, written by tools/release_feed.py and read by path, so
            // tests/test_release_feed.py and UpdaterTests compare the same bytes. Not resources:
            // nothing in a bundle reads them.
            exclude: ["Fixtures"]
        ),
    ]
)
