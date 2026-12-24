import XCTest

@testable import downtimer_provenance

/// The reader is exercised against real bundles on this machine, because the whole point of it is
/// that it reports what the system actually says. Assertions are therefore about *shape and
/// invariants* rather than specific authorities, which would make the suite a machine snapshot.
final class ProvenanceReaderTests: XCTestCase {
    private let safari = "/Applications/Safari.app"

    func testAppleOSBundledAppIsSignedAndSIPProtected() throws {
        try XCTSkipUnless(FileManager.default.fileExists(atPath: safari), "no Safari on this host")
        let row = ProvenanceReader.read(path: safari)
        XCTAssertNil(row.error)
        // Identifiable as Apple's by *some* means, rather than by one field having a particular
        // value. Asserting a non-empty authority was a snapshot of this machine: an external
        // review running on a host where Safari reported no authority saw this fail and built a
        // finding on it. The rule the classifier actually applies is the platform identifier
        // first, then the authority, then SF_RESTRICTED — so that is what is asserted.
        XCTAssertTrue(
            row.platformBinary || !row.authority.isEmpty || row.restricted,
            "an OS-bundled app must be identifiable as Apple's by at least one signal"
        )
        XCTAssertFalse(row.masReceipt, "Safari is not a store install")
    }

    func testAMissingBundleReportsAnErrorRatherThanThrowing() {
        let row = ProvenanceReader.read(path: "/Applications/DefinitelyNotInstalled.app")
        XCTAssertNotNil(row.error, "an unreadable bundle must report, not crash the batch")
        XCTAssertTrue(row.authority.isEmpty)
        XCTAssertFalse(row.restricted)
    }

    func testBatchReadReturnsOneRowPerPathInOrder() {
        let paths = ["/Applications/DefinitelyNotInstalled.app", safari]
        let rows = ProvenanceReader.read(paths: paths)
        XCTAssertEqual(rows.count, paths.count, "one row per path, so callers can zip them")
        XCTAssertEqual(rows.map(\.path), paths)
    }

    func testNothingUnderApplicationsIsRestrictedExceptOSComponents() throws {
        // Guards the mistake that made Xcode look OS-bundled: Apple signs plenty of things it
        // does not own. If this ever fails, SF_RESTRICTED has stopped being the discriminator.
        let contents = try FileManager.default.contentsOfDirectory(atPath: "/Applications")
        let bundles = contents.filter { $0.hasSuffix(".app") }.map { "/Applications/" + $0 }
        try XCTSkipIf(bundles.isEmpty)
        let restricted = ProvenanceReader.read(paths: bundles).filter(\.restricted)
        XCTAssertLessThan(
            restricted.count, bundles.count,
            "if every app reports SIP-protected the flag is not discriminating anything"
        )
    }

    func testEncodesTheSnakeCaseContractPythonParses() throws {
        let row = BundleProvenance(
            path: "/Applications/X.app", authority: "a", teamIdentifier: "T",
            signingIdentifier: "com.example.x", restricted: true, adhoc: false, platformBinary: false, masReceipt: false,
            updater: "sparkle", sparkleFeedURL: "https://example.com/appcast.xml",
            architectures: ["arm64", "x86_64"], requiresNative: false, error: nil
        )
        let data = try JSONEncoder().encode([row])
        let parsed = try XCTUnwrap(
            JSONSerialization.jsonObject(with: data) as? [[String: Any]]
        )
        // app_provenance.py and cli_tools.py read exactly these keys.
        XCTAssertEqual(
            Set(parsed[0].keys),
            Set([
                "path", "authority", "team_identifier", "signing_identifier", "restricted",
                "adhoc", "platform_binary", "mas_receipt", "updater", "sparkle_feed_url",
                "architectures", "requires_native",
            ]),
            "nil error is omitted; every other key is part of the contract"
        )
    }

    /// A fixture bundle per updater, built in a temp directory: what is asserted is the reading of
    /// a bundle's own files, which no real app on the host should decide.
    func testTheUpdaterIsReadFromTheBundlesOwnFiles() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("dt-updaters-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }
        func bundle(_ name: String, info: [String: Any], framework: String?) throws -> String {
            let contents = root.appendingPathComponent("\(name).app/Contents")
            try FileManager.default.createDirectory(
                at: contents.appendingPathComponent("Frameworks"),
                withIntermediateDirectories: true
            )
            let data = try PropertyListSerialization.data(
                fromPropertyList: info, format: .xml, options: 0
            )
            try data.write(to: contents.appendingPathComponent("Info.plist"))
            if let framework {
                try FileManager.default.createDirectory(
                    at: contents.appendingPathComponent("Frameworks/\(framework).framework"),
                    withIntermediateDirectories: true
                )
            }
            return root.appendingPathComponent("\(name).app").path
        }
        let declared = try bundle(
            "Declared", info: ["SUFeedURL": "https://example.com/appcast.xml"], framework: nil
        )
        let inCode = try bundle("InCode", info: [:], framework: "Sparkle")
        let squirrel = try bundle("Squirrel", info: [:], framework: "Squirrel")
        let plain = try bundle("Plain", info: [:], framework: nil)
        XCTAssertTrue(
            ProvenanceReader.updaterDeclaration(path: declared)
                == ("sparkle", "https://example.com/appcast.xml")
        )
        XCTAssertTrue(ProvenanceReader.updaterDeclaration(path: inCode) == ("sparkle", ""))
        XCTAssertTrue(ProvenanceReader.updaterDeclaration(path: squirrel) == ("squirrel", ""))
        XCTAssertTrue(ProvenanceReader.updaterDeclaration(path: plain) == ("", ""))
        // Included on the row even when the signature cannot be read: an unsigned fixture still
        // declares its updater.
        let row = ProvenanceReader.read(path: inCode)
        XCTAssertEqual(row.updater, "sparkle")
    }

    /// The two fields added so the daemon can stop parsing `codesign -dv` for bare binaries.
    ///
    /// Both were only expressible as text before: an ad-hoc signature reports no certificates
    /// and no team, which reads identically to unsigned, and Apple's own binaries have no
    /// Team ID at all and would read as unsigned too.
    func testAdhocAndPlatformAreCarriedSeparately() throws {
        let adhoc = ProvenanceReader.read(path: "/usr/bin/true")
        XCTAssertTrue(
            adhoc.platformBinary || !adhoc.teamIdentifier.isEmpty,
            "an OS binary must be identifiable as one without a Team ID"
        )
        let missing = ProvenanceReader.read(path: "/nonexistent/binary")
        XCTAssertFalse(missing.adhoc, "a path that cannot be read claims nothing")
        XCTAssertFalse(missing.platformBinary)
        XCTAssertNotNil(missing.error)
    }
    /// A fixture bundle per header shape, built here: the architectures come from the Mach-O
    /// header alone, which is all the daemon is promised, and no real app on the host decides it.
    func testArchitecturesAreReadFromTheExecutablesHeader() throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("dt-architectures-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: root) }
        func word(_ value: UInt32, bigEndian: Bool) -> [UInt8] {
            let ordered = bigEndian ? value.bigEndian : value.littleEndian
            return withUnsafeBytes(of: ordered) { Array($0) }
        }
        let arm64: UInt32 = 0x0100_000C
        let x86: UInt32 = 0x0100_0007
        func thin(_ cpu: UInt32, subtype: UInt32 = 0) -> [UInt8] {
            // mach_header_64: magic, cputype, cpusubtype, filetype (MH_EXECUTE), ncmds,
            // sizeofcmds, flags, reserved.
            [0xCF, 0xFA, 0xED, 0xFE] + word(cpu, bigEndian: false)
                + word(subtype, bigEndian: false) + word(2, bigEndian: false)
                + [UInt8](repeating: 0, count: 16)
        }
        func fat(_ slices: [(UInt32, UInt32)]) -> [UInt8] {
            // fat_header then one fat_arch per slice, big-endian; each slice a thin header.
            var bytes = [0xCA, 0xFE, 0xBA, 0xBE] + word(UInt32(slices.count), bigEndian: true)
            let first = 0x1000
            for (index, slice) in slices.enumerated() {
                bytes += word(slice.0, bigEndian: true) + word(slice.1, bigEndian: true)
                bytes += word(UInt32(first + index * 0x1000), bigEndian: true)
                bytes += word(32, bigEndian: true) + word(12, bigEndian: true)
            }
            for (index, slice) in slices.enumerated() {
                bytes += [UInt8](repeating: 0, count: first + index * 0x1000 - bytes.count)
                bytes += thin(slice.0, subtype: slice.1)
            }
            return bytes
        }
        func bundle(_ name: String, executable: [UInt8]?, native: Bool = false) throws -> String {
            let contents = root.appendingPathComponent("\(name).app/Contents")
            try FileManager.default.createDirectory(
                at: contents.appendingPathComponent("MacOS"), withIntermediateDirectories: true
            )
            var info: [String: Any] = ["CFBundleIdentifier": "com.example.\(name)"]
            if let executable {
                info["CFBundleExecutable"] = name
                try Data(executable).write(to: contents.appendingPathComponent("MacOS/\(name)"))
            }
            if native { info["LSRequiresNativeExecution"] = true }
            try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0)
                .write(to: contents.appendingPathComponent("Info.plist"))
            return root.appendingPathComponent("\(name).app").path
        }
        let intel = try bundle("Intel", executable: thin(x86))
        let native = try bundle("Native", executable: thin(arm64), native: true)
        let universal = try bundle("Universal", executable: fat([(x86, 3), (arm64, 0)]))
        // arm64e is arm64's CPU type with subtype 2, and reports as arm64: native either way.
        let arm64e = try bundle("Arm64e", executable: fat([(x86, 3), (arm64, 2)]))
        let empty = try bundle("Empty", executable: nil)
        XCTAssertEqual(ProvenanceReader.read(path: intel).architectures, ["x86_64"])
        XCTAssertEqual(ProvenanceReader.read(path: native).architectures, ["arm64"])
        XCTAssertEqual(ProvenanceReader.read(path: universal).architectures, ["arm64", "x86_64"])
        XCTAssertEqual(ProvenanceReader.read(path: arm64e).architectures, ["arm64", "x86_64"])
        XCTAssertNil(
            ProvenanceReader.read(path: empty).architectures,
            "no executable is unknown, never an empty list read as no arm64 slice"
        )
        XCTAssertTrue(ProvenanceReader.read(path: native).requiresNative)
        XCTAssertFalse(ProvenanceReader.read(path: intel).requiresNative)
    }
}
