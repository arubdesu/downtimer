import CryptoKit
import XCTest

@testable import Downtimer

/// The experimental updater, against fixture bundles under a temp directory and fixture feeds.
/// Nothing here reaches the network except the loopback server the integration test starts, and
/// nothing touches an installed app, the support directory or launchd.
final class UpdaterTests: XCTestCase {
    /// RFC 8032 section 7.1, test 1. `tools/release_feed.py` signed the fixtures with it.
    static let rfcSeed = Data(hex: "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    static let rfcPublic = Data(hex: "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        .base64EncodedString()
    static let fixtures = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("Fixtures")
    static let team = "ABCDE12345"

    var root: URL!

    override func setUpWithError() throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("UpdaterTests-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: root)
    }

    // MARK: - Feed

    func testTheFixtureFeedParses() throws {
        let data = try Data(contentsOf: Self.fixtures.appendingPathComponent("update-feed.xml"))
        let parsed = try UpdateFeed.parse(data)
        XCTAssertEqual(parsed.dropped, [])
        XCTAssertEqual(parsed.items.count, 1)
        let item = try XCTUnwrap(parsed.items.first)
        XCTAssertEqual(item.build, "20261212.1200")
        XCTAssertEqual(item.shortVersion, "0.2.0")
        XCTAssertEqual(item.minimumSystemVersion, "13.0")
        XCTAssertEqual(item.url.absoluteString, "https://updates.example.com/Downtimer-0.2.0.zip")
        XCTAssertEqual(item.length, 714)
        XCTAssertFalse(item.edSignature.isEmpty)
    }

    func testAnItemMissingItsSignatureIsDroppedWithItsReason() throws {
        let feed = Self.feed(items: [
            Self.item(build: "2", signature: ""),
            Self.item(build: "3", signature: "c2ln"),
        ])
        let parsed = try UpdateFeed.parse(Data(feed.utf8))
        XCTAssertEqual(parsed.items.map(\.build), ["3"])
        XCTAssertEqual(parsed.dropped, ["item 1: build 2: no sparkle:edSignature"])
    }

    func testSomethingThatIsNotAFeedIsRefused() {
        XCTAssertThrowsError(try UpdateFeed.parse(Data("<html><body/></html>".utf8)))
        XCTAssertThrowsError(try UpdateFeed.parse(Data("not xml".utf8)))
    }

    /// Sparkle's deltas are enclosures too, inside `<sparkle:deltas>` after the full archive; read
    /// into the same fields, the last delta replaced the full archive and could never be staged.
    func testADeltaEnclosureDoesNotReplaceTheFullArchive() throws {
        let feed = """
            <?xml version="1.0" encoding="utf-8"?>
            <rss version="2.0" xmlns:sparkle="\(UpdateFeed.sparkleNamespace)">
              <channel><title>Downtimer</title>
                <item><title>Downtimer</title>
                  <sparkle:version>20261212.1200</sparkle:version>
                  <enclosure url="https://updates.example.com/full.zip" length="12" sparkle:edSignature="ZnVsbA=="/>
                  <sparkle:deltas>
                    <enclosure url="https://updates.example.com/delta.delta" length="3" sparkle:deltaFrom="20261201.0000" sparkle:edSignature="ZGVsdGE="/>
                  </sparkle:deltas>
                </item>
              </channel>
            </rss>
            """
        let parsed = try UpdateFeed.parse(Data(feed.utf8))
        XCTAssertEqual(parsed.dropped, [])
        let item = try XCTUnwrap(parsed.items.first)
        XCTAssertEqual(item.url.absoluteString, "https://updates.example.com/full.zip")
        XCTAssertEqual(item.length, 12)
        XCTAssertEqual(item.edSignature, "ZnVsbA==")
    }

    func testSelectionTakesTheNewestBuildThisMacCanRun() throws {
        let feed = Self.feed(items: [
            Self.item(build: "20261201.0000"),
            Self.item(build: "20261212.1200", minimum: "99.0"),
            Self.item(build: "20261210.100"),
        ])
        let items = try UpdateFeed.parse(Data(feed.utf8)).items
        let system = OperatingSystemVersion(majorVersion: 26, minorVersion: 1, patchVersion: 0)
        let selected = UpdateFeed.select(items, runningBuild: "20261205.0000", system: system)
        XCTAssertEqual(selected, .newer(items[2]))
        let refused = UpdateFeed.select(
            items, runningBuild: "20261205.0000", system: system, refused: ["20261210.100"]
        )
        guard case .current(let why) = refused else { return XCTFail("\(refused)") }
        XCTAssertTrue(why.contains("needs macOS 99.0"), why)
        XCTAssertTrue(why.contains("failed its health check"), why)
    }

    func testBuildNumbersCompareByComponentAndUnknownIsNotOlder() {
        XCTAssertEqual(BuildNumber.compare("20261212.900", "20261212.1200"), .orderedAscending)
        XCTAssertEqual(BuildNumber.compare("20261212.1200", "20261212.1200.0"), .orderedSame)
        XCTAssertNil(BuildNumber.compare("0.2.0 (abc)", "20261212.1200"))
    }

    // MARK: - Signatures

    func testTheReleaseToolsSignatureVerifiesWithCryptoKit() throws {
        let archive = try Data(contentsOf: Self.fixtures.appendingPathComponent("update-archive.zip"))
        let feed = try Data(contentsOf: Self.fixtures.appendingPathComponent("update-feed.xml"))
        let item = try XCTUnwrap(try UpdateFeed.parse(feed).items.first)
        XCTAssertTrue(ArchiveSignature.verify(
            archive: archive, signatureBase64: item.edSignature, publicKeyBase64: Self.rfcPublic
        ))
        var tampered = archive
        tampered[tampered.count / 2] ^= 0x01
        XCTAssertFalse(ArchiveSignature.verify(
            archive: tampered, signatureBase64: item.edSignature, publicKeyBase64: Self.rfcPublic
        ))
        let otherKey = Curve25519.Signing.PrivateKey().publicKey.rawRepresentation.base64EncodedString()
        XCTAssertFalse(ArchiveSignature.verify(
            archive: archive, signatureBase64: item.edSignature, publicKeyBase64: otherKey
        ))
    }

    // MARK: - Code signature

    func testABundleSignedByAnotherTeamIsRefused() throws {
        let bundle = try makeBundle(root.appendingPathComponent("Downtimer.app"), build: "2")
        let other = FakeSigning(running: Self.team, facts: SigningFacts(
            valid: true, teamIdentifier: "ZYXWV98765", failure: nil
        ))
        let verdict = UpdateVerification.verifyBundle(
            at: bundle, expectedBuild: "2", runningTeam: Self.team, reader: other
        )
        XCTAssertEqual(verdict, .refused("signed by team ZYXWV98765, and this copy by \(Self.team)"))
        let same = FakeSigning(running: Self.team, facts: .accepted(Self.team))
        XCTAssertEqual(
            UpdateVerification.verifyBundle(
                at: bundle, expectedBuild: "2", runningTeam: Self.team, reader: same
            ),
            .accepted
        )
        XCTAssertEqual(
            UpdateVerification.verifyBundle(at: bundle, expectedBuild: "2", runningTeam: nil, reader: same),
            .refused("this copy is not team-signed, so there is no team to compare")
        )
    }

    func testABundleWhoseBuildDiffersFromTheFeedIsRefused() throws {
        let bundle = try makeBundle(root.appendingPathComponent("Downtimer.app"), build: "3")
        let verdict = UpdateVerification.verifyBundle(
            at: bundle, expectedBuild: "2", runningTeam: Self.team,
            reader: FakeSigning(running: Self.team, facts: .accepted(Self.team))
        )
        XCTAssertEqual(verdict, .refused("the feed named build 2 and the app is 3"))
    }

    /// The real Security framework reader on an ad hoc fixture: it reads the signature as valid
    /// against a requirement the fixture meets, and refuses the team requirement, naming no team.
    func testAnAdHocBundleFailsTheTeamRequirementThroughSecStaticCode() throws {
        let bundle = try makeBundle(
            root.appendingPathComponent("Downtimer.app"), build: "2", machO: true
        )
        let checks = bundle.appendingPathComponent("Contents/Helpers/Downtimer Checks.app")
        XCTAssertEqual(Self.run("/usr/bin/codesign", ["--force", "--sign", "-", checks.path]), 0)
        XCTAssertEqual(Self.run("/usr/bin/codesign", ["--force", "--sign", "-", bundle.path]), 0)
        XCTAssertEqual(Self.run("/usr/bin/codesign", ["--verify", "--deep", "--strict", bundle.path]), 0)
        let reader = SecuritySigningReader()
        let met = reader.check(
            bundle: bundle, requirement: "identifier \"\(AppIdentity.mainBundleIdentifier)\""
        )
        XCTAssertTrue(met.valid, met.failure ?? "")
        let team = reader.check(bundle: bundle, requirement: UpdateVerification.requirement(team: Self.team))
        XCTAssertFalse(team.valid)
        XCTAssertNil(team.teamIdentifier)
        let verdict = UpdateVerification.verifyBundle(
            at: bundle, expectedBuild: "2", runningTeam: Self.team, reader: reader
        )
        guard case .refused(let why) = verdict else { return XCTFail("an ad hoc bundle was accepted") }
        XCTAssertTrue(why.hasPrefix("signature:"), why)
    }

    // MARK: - Locks, swap and rollback

    func testARunningLightDefersTheSwap() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let held = try holdLock("git")
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }), .deferred("the git light is running"))
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertNotNil(installer.stagedRecord())
        close(held)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }), .swapped(note: nil))
        XCTAssertEqual(build(at: layout.installedApp), "2")
        XCTAssertEqual(build(at: layout.previousApp), "1")
        XCTAssertNil(installer.stagedRecord())
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.stagedApp.path))
    }

    /// A scheduled check holds `checks.lock` shared from before its start delay: the install waits
    /// for it, and the next attempt swaps once it exits.
    func testACheckAsleepInItsStartDelayDefersTheSwap() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let waiting = try holdChecksLock()
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }),
                       .deferred("a scheduled check is waiting to start or running"))
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertNotNil(installer.stagedRecord())
        for light in UpdateRunLocks.lights {
            let handle = open(RunLock.url(light: light, directory: lockDirectory).path, O_CREAT | O_RDWR, 0o644)
            XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0, "\(light)'s run lock was left held")
            close(handle)
        }
        close(waiting)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }), .swapped(note: nil))
        XCTAssertEqual(build(at: layout.installedApp), "2")
    }

    /// A rollback does not wait for a check asleep in its start delay, which may be a run of the
    /// failed build itself; that run stops by itself when it wakes in a replaced bundle.
    func testARollbackDoesNotWaitForACheckAsleepInItsStartDelay() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }), .swapped(note: nil))
        let waiting = try holdChecksLock()
        defer { close(waiting) }
        guard case .swapped = installer.rollBack() else { return XCTFail("the rollback waited") }
        XCTAssertEqual(build(at: layout.installedApp), "1")
    }

    func testExactlyOnePreviousVersionIsKept() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }), .swapped(note: nil))
        try stage(build: "3", in: layout)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }), .swapped(note: nil))
        XCTAssertEqual(build(at: layout.installedApp), "3")
        XCTAssertEqual(build(at: layout.previousApp), "2")
        let kept = try FileManager.default.contentsOfDirectory(
            atPath: layout.previousApp.deletingLastPathComponent().path
        )
        XCTAssertEqual(kept, ["Downtimer.app"])
    }

    func testRollbackRestoresThePreviousAndRefusesTheFailedBuild() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }), .swapped(note: nil))
        XCTAssertEqual(installer.rollBack(), .swapped(note: nil))
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.previousApp.path))
        XCTAssertEqual(installer.refusedBuilds(), ["2"])
    }

    func testTheWatcherRollsBackWhenTheMenubarNeverComesUp() throws {
        let layout = try installedLayout()
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed) { _ in nil })
        var clock = armed
        var relaunched: [URL] = []
        var stopped = 0
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { clock },
            sleep: { clock = clock.addingTimeInterval($0) },
            stopFailedCopies: { stopped += 1 }, relaunch: { relaunched.append($0) }, uptime: { nil }
        )
        XCTAssertEqual(outcome, .rolledBack(
            "build 2's menubar did not come up within 30s; build 2 ran out of time once, and may be offered again"
        ))
        XCTAssertEqual(outcome.exitStatus, 2)
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertEqual(relaunched, [layout.installedApp])
        XCTAssertEqual(stopped, 1)
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.pendingHealth.path))
        XCTAssertGreaterThan(clock.timeIntervalSince(armed), UpdateHealth.menubarDeadline)
    }

    func testTheWatcherLeavesAHealthyBuildInPlace() throws {
        let layout = try installedLayout()
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed) { _ in nil })
        let stamp = ISO8601DateFormatter().string(from: armed.addingTimeInterval(5))
        UpdateHealth.write(HealthReport(
            build: "2", menubarUTC: stamp, daemonImports: true, checksDryRun: true, failures: []
        ), in: layout)
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { armed.addingTimeInterval(6) },
            sleep: { _ in XCTFail("a healthy report needs no wait") },
            stopFailedCopies: { XCTFail("nothing to stop") }, relaunch: { _ in XCTFail("no relaunch") }
        )
        XCTAssertEqual(outcome, .healthy)
        XCTAssertEqual(build(at: layout.installedApp), "2")
        XCTAssertEqual(build(at: layout.previousApp), "1")
    }

    func testAWatcherThatCannotTakeTheLocksGivesUpWithoutSwapping() throws {
        let layout = try installedLayout()
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed) { _ in nil })
        let held = try holdLock("thirdparty")
        defer { close(held) }
        var clock = armed.addingTimeInterval(31)
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { clock },
            sleep: { clock = clock.addingTimeInterval($0) },
            stopFailedCopies: {}, relaunch: { _ in }, lockWait: 10, uptime: { nil }
        )
        guard case .rollbackFailed(let why) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertTrue(why.contains("the thirdparty light is running"), why)
        XCTAssertEqual(build(at: layout.installedApp), "2")
    }

    // MARK: - The install transaction and its recovery

    /// A move to `previous/` that fails after the swap swaps back: no build is installed with
    /// nothing to roll back to, and the health check is never armed.
    func testAPreviousVersionThatCannotBeKeptUndoesTheSwap() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let previousFolder = layout.previousApp.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: previousFolder, withIntermediateDirectories: true)
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: previousFolder.path)
        defer {
            try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: previousFolder.path)
        }
        var armed = 0
        let outcome = installer.install(signing: acceptAll, arm: { _, _ in armed += 1; return nil })
        guard case .failed(let why) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertTrue(why.hasPrefix("the previous version could not be kept: "), why)
        XCTAssertTrue(why.hasSuffix("; the swap was undone"), why)
        XCTAssertEqual(armed, 0)
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertEqual(build(at: layout.stagedApp), "2")
        XCTAssertEqual(installer.stagedRecord()?.build, "2")
        XCTAssertNil(installer.interruptedInstall())
    }

    /// Arming runs under the locks the swap took, so a light starting in between cannot take one
    /// and leave the undo busy; the record of the install exists while it runs.
    func testArmingRunsUnderTheSwapsLocksAndAFailurePutsTheInstallBack() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var lightStarted: Bool?
        var intentWhileArming: InstallIntent?
        let outcome = installer.install(signing: acceptAll, arm: { _, _ in
            intentWhileArming = installer.interruptedInstall()
            let handle = open(RunLock.url(light: "git", directory: self.lockDirectory).path, O_CREAT | O_RDWR, 0o644)
            lightStarted = flock(handle, LOCK_EX | LOCK_NB) == 0
            close(handle)
            return "launchctl bootstrap exited 5"
        })
        XCTAssertEqual(lightStarted, false, "a light took its lock between the swap and the arming")
        XCTAssertEqual(intentWhileArming?.fromBuild, "1")
        XCTAssertEqual(intentWhileArming?.toBuild, "2")
        XCTAssertEqual(outcome, .failed(
            "the health check could not be armed: launchctl bootstrap exited 5; the install was put back"
        ))
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertEqual(build(at: layout.stagedApp), "2")
        XCTAssertEqual(installer.stagedRecord()?.build, "2")
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.previousApp.path))
        XCTAssertNil(installer.interruptedInstall())
    }

    /// The four places a crash can leave an install, each finished from the builds on disk.
    func testAnInterruptedInstallIsFinishedFromWhatIsOnDisk() throws {
        let files = FileManager.default
        let intent = InstallIntent(fromBuild: "1", toBuild: "2", startedUTC: "2026-12-25T00:00:00Z")
        func interrupted(installed: String, staged: String?, previous: String?) throws -> UpdateLayout {
            try? files.removeItem(at: root.appendingPathComponent("Applications"))
            let layout = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
            try makeBundle(layout.installedApp, build: installed)
            if let staged { try makeBundle(layout.stagedApp, build: staged) }
            if let previous { try makeBundle(layout.previousApp, build: previous) }
            try JSONEncoder().encode(StagedRecord(build: "2", shortVersion: "0.2.0", stagedUTC: "x"))
                .write(to: layout.stagedRecord)
            try JSONEncoder().encode(intent).write(to: layout.installIntent)
            return layout
        }
        // After the swap, before the old version moved to previous/.
        var layout = try interrupted(installed: "2", staged: "1", previous: nil)
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertNotNil(installer.interruptedInstall())
        XCTAssertEqual(
            installer.install(signing: acceptAll, arm: { _, _ in nil }),
            .failed("the install of build 2 at 2026-12-25T00:00:00Z was interrupted and is not finished yet"),
            "staged/ holds the old version, which no second install may swap in"
        )
        var armed: [String] = []
        XCTAssertEqual(
            installer.recover(arm: { armed.append("\($0) -> \($1)"); return nil }),
            UpdateInstaller.Recovery(
                note: "the install of build 2 at 2026-12-25T00:00:00Z was interrupted after the swap; its "
                    + "health check is armed now", armed: true, toBuild: "2", awaitsReport: true
            )
        )
        XCTAssertEqual(armed, ["1 -> 2"])
        XCTAssertEqual(build(at: layout.previousApp), "1")
        XCTAssertNil(installer.stagedRecord())
        XCTAssertNil(installer.interruptedInstall())

        // After the move, before the health check was armed.
        layout = try interrupted(installed: "2", staged: nil, previous: "1")
        installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        armed = []
        XCTAssertNotNil(installer.recover(arm: { armed.append("\($0) -> \($1)"); return "exit 5" }))
        XCTAssertEqual(armed, ["1 -> 2"])
        XCTAssertNotNil(installer.interruptedInstall(), "an arming that failed is tried again next launch")

        // Before the swap.
        layout = try interrupted(installed: "1", staged: "2", previous: nil)
        installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(
            installer.recover(arm: { _, _ in XCTFail("nothing to arm"); return nil })?.note,
            "the install of build 2 at 2026-12-25T00:00:00Z was interrupted before it finished, and build 1 "
                + "is installed; build 2 stays staged"
        )
        XCTAssertNil(installer.interruptedInstall())

        // Putting back stopped halfway: the new build is in previous/.
        layout = try interrupted(installed: "1", staged: nil, previous: "2")
        installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertTrue(installer.recover(arm: { _, _ in nil })?.note.hasSuffix("build 2 stays staged") ?? false)
        XCTAssertEqual(build(at: layout.stagedApp), "2")
        XCTAssertFalse(files.fileExists(atPath: layout.previousApp.path))

        // Neither build installed: a build installed by hand. Nothing is moved, a pending check
        // for build 2 is disarmed so no watcher swaps over build 3, and updates go on.
        layout = try interrupted(installed: "3", staged: "2", previous: "1")
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date()) { _ in nil })
        installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertTrue(installer.recover(arm: { _, _ in nil })?.note.contains("taken as installed by hand") ?? false)
        XCTAssertNil(installer.interruptedInstall())
        XCTAssertNil(UpdateHealth.pending(in: layout))
        XCTAssertEqual(build(at: layout.installedApp), "3")
        XCTAssertEqual(build(at: layout.previousApp), "1")
        XCTAssertEqual(
            installer.rollBack(expectedInstalled: "2"),
            .failed("the installed build is 3, not 2; nothing was rolled back"),
            "a watcher already judging build 2 does not swap out build 3"
        )
        XCTAssertEqual(build(at: layout.installedApp), "3")
    }

    /// A timeout says nothing about whether the build works: the first is rolled back and the build
    /// may be offered again, the second refuses it. A failed probe refuses it at once.
    func testATimeoutRefusesABuildOnlyTheSecondTime() throws {
        for (cause, refused, timedOut) in [
            (UpdateInstaller.RollbackCause.timedOut, Set<String>(), Set(["2"])),
            (.timedOut, Set(["2"]), Set(["2"])),
        ] {
            try? FileManager.default.removeItem(at: root.appendingPathComponent("Applications/Downtimer.app"))
            let layout = try installedLayout()
            let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
            guard case .swapped = installer.rollBack(cause: cause) else { return XCTFail("no rollback") }
            XCTAssertEqual(build(at: layout.installedApp), "1")
            XCTAssertEqual(installer.refusedBuilds(), refused)
            XCTAssertEqual(installer.timedOutBuilds(), timedOut)
        }
        let report = HealthReport(
            build: "2", menubarUTC: "2027-01-15T08:00:04Z", daemonImports: nil, checksDryRun: nil,
            failures: ["the daemon's import did not finish within 30s"], timedOut: true
        )
        let pending = PendingHealth(
            fromBuild: "1", toBuild: "2", armedUTC: "2027-01-15T08:00:00Z", installedApp: "/tmp/Downtimer.app"
        )
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: Date(timeIntervalSince1970: 1_800_000_000)),
            .timedOut("the daemon's import did not finish within 30s")
        )
        let probed = UpdateHealth.probe(app: URL(fileURLWithPath: "/tmp/Fixture/Downtimer.app"), python: "/p") { _, _ in
            UpdateHealth.stoppedAtLimit
        }
        XCTAssertTrue(probed.timedOut)
        XCTAssertNil(probed.daemonImports, "a stopped probe established nothing")
        XCTAssertNil(probed.checksDryRun, "a stopped dry run established nothing either")
        XCTAssertEqual(probed.failures, ["the daemon's import did not finish within 30s",
                                         "Downtimer Checks' dry run did not finish within 30s"])
    }

    // MARK: - Round 1 review: recovery, races and the floor

    /// A crash just after the swap: the new build installed, the old one in `staged/`, and the
    /// journal naming both. `previous/` cannot be written, so the move fails: the journal and
    /// `staged.json` stay, the old build stays in `staged/`, nothing is armed, and the next
    /// recovery, once it can move it, secures it and arms.
    func testARecoveryThatCannotKeepThePreviousVersionKeepsTheJournal() throws {
        let layout = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
        try makeBundle(layout.installedApp, build: "2")
        try stage(build: "1", in: layout)
        try JSONEncoder().encode(StagedRecord(build: "2", shortVersion: "0.2.0", stagedUTC: "x"))
            .write(to: layout.stagedRecord)
        try JSONEncoder().encode(InstallIntent(fromBuild: "1", toBuild: "2", startedUTC: "t"))
            .write(to: layout.installIntent)
        let previousFolder = layout.previousApp.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: previousFolder, withIntermediateDirectories: true)
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: previousFolder.path)
        defer {
            try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: previousFolder.path)
        }
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var armed = 0
        let outcome = try XCTUnwrap(installer.recover(arm: { _, _ in armed += 1; return nil }))
        XCTAssertTrue(outcome.note.contains("could not be moved to previous/"), outcome.note)
        XCTAssertFalse(outcome.armed)
        XCTAssertEqual(armed, 0)
        XCTAssertNotNil(installer.interruptedInstall())
        XCTAssertEqual(installer.stagedRecord()?.build, "2")
        XCTAssertEqual(build(at: layout.stagedApp), "1")
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: previousFolder.path)
        XCTAssertEqual(installer.recover(arm: { _, _ in armed += 1; return nil })?.armed, true)
        XCTAssertEqual(build(at: layout.previousApp), "1")
        XCTAssertNil(installer.interruptedInstall())
    }

    /// A recovery that has to wait for a running light stops the look: nothing is fetched, so
    /// staging cannot replace `staged/`, which holds the old build, the only rollback copy. The
    /// next look recovers, reports on the build it armed for, and then stages.
    @MainActor
    func testADeferredRecoveryStopsTheLookBeforeAnythingIsStaged() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], writesPending: true)
        let layout = harness.layout
        try stage(build: "20261101.0000", in: layout)
        try JSONEncoder().encode(StagedRecord(build: "20261201.0000", shortVersion: "0.1.0", stagedUTC: "x"))
            .write(to: layout.stagedRecord)
        try JSONEncoder().encode(InstallIntent(fromBuild: "20261101.0000", toBuild: "20261201.0000", startedUTC: "t"))
            .write(to: layout.installIntent)
        let held = try holdLock("apple")
        await harness.offer.check()
        XCTAssertEqual(harness.transport.fetches, 0)
        XCTAssertTrue(harness.offer.note.contains("finishing it waits: the apple light is running"), harness.offer.note)
        XCTAssertEqual(build(at: layout.stagedApp), "20261101.0000")
        close(held)
        await harness.offer.check()
        XCTAssertEqual(build(at: layout.previousApp), "20261101.0000")
        XCTAssertEqual(harness.armed, ["20261101.0000 -> 20261201.0000"])
        XCTAssertEqual(UpdateHealth.report(in: layout)?.build, "20261201.0000", "the armed build reported")
        XCTAssertEqual(harness.transport.fetches, 0, "nothing is staged while the armed build's check is in flight")
        XCTAssertTrue(harness.offer.note.contains("is in flight"), harness.offer.note)
        try FileManager.default.removeItem(at: layout.pendingHealth)
        await harness.offer.check()
        XCTAssertEqual(harness.transport.fetches, 1)
        XCTAssertEqual(build(at: layout.stagedApp), "20261212.1200")
    }

    /// A look asked for while one runs, as *Check for Updates* during the daily look, starts no
    /// second: it waits for the running one and returns with that look's answer.
    @MainActor
    func testALookAskedForWhileOneRunsJoinsItRatherThanStartingASecond() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let offer = try XCTUnwrap(harness.offer)
        let gate = FetchGate()
        harness.transport.beforeFetch = { await gate.wait() }
        XCTAssertFalse(offer.isChecking)
        let first = Task { @MainActor in await offer.check() }
        while !offer.isChecking { await Task.yield() }
        var secondReturned = false
        let second = Task { @MainActor in
            await offer.check()
            secondReturned = true
        }
        for _ in 0..<50 { await Task.yield() }
        XCTAssertFalse(secondReturned, "the second look returned before the running one ended")
        XCTAssertTrue(offer.isChecking)
        await gate.open()
        await first.value
        await second.value
        XCTAssertTrue(secondReturned)
        XCTAssertEqual(harness.transport.fetches, 1, "one look, not two")
        XCTAssertEqual(harness.transport.downloads, 1)
        XCTAssertFalse(offer.isChecking)
        XCTAssertEqual(offer.note, "build 20261212.1200 is staged")
        XCTAssertTrue(offer.isStaged)
    }

    /// An install that starts while a download is awaited: staging reads the journal again under
    /// the directory lock before it replaces `staged/`, and refuses.
    @MainActor
    func testStagingReadsTheJournalAgainAfterTheDownload() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        harness.transport.duringDownload = {
            try self.stage(build: "20261101.0000", in: layout)
            try JSONEncoder().encode(InstallIntent(fromBuild: "20261101.0000", toBuild: "20261201.0000", startedUTC: "t"))
                .write(to: layout.installIntent)
        }
        await harness.offer.check()
        XCTAssertEqual(
            harness.offer.note,
            "failed: the install of build 20261201.0000 at t was interrupted and is not finished yet"
        )
        XCTAssertEqual(build(at: layout.stagedApp), "20261101.0000", "the installed version was not replaced")
    }

    /// Only a build whose archive verified raises the floor: an unsigned item with a huge build
    /// number, or one this macOS cannot run, raises nothing, and the honest feed after it stages.
    @MainActor
    func testAnUnsignedHighBuildDoesNotRaiseTheFloor() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let honest = harness.transport.feed
        harness.transport.feed = Data(Self.feed(items: [
            Self.item(build: "99991231.0000", length: 15, signature: "c2ln"),
        ]).utf8)
        await harness.offer.check()
        XCTAssertTrue(harness.offer.note.contains("Ed25519 signature does not verify"), harness.offer.note)
        harness.transport.feed = Data(Self.feed(items: [
            Self.item(build: "99991231.0000", minimum: "999.0", length: 15, signature: "c2ln"),
        ]).utf8)
        await harness.offer.check()
        let installer = UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.feedFloors(), [:])
        harness.transport.feed = honest
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        XCTAssertEqual(installer.feedFloors()["https://updates.example.com/index.xml"]?.build, "20261212.1200")
    }

    /// Builds that are not build numbers are left out of the newest, so a feed of an unreadable
    /// build and an older one is still compared by the older one. Floors are kept per feed URL.
    @MainActor
    func testTheFloorIgnoresUnreadableBuildsAndIsKeptPerFeed() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        try FileManager.default.createDirectory(at: harness.layout.directory, withIntermediateDirectories: true)
        try JSONEncoder().encode([
            "https://updates.example.com/index.xml": FeedFloor(build: "20261231.0000", seenUTC: "t"),
            "https://other.example.com/index.xml": FeedFloor(build: "30000101.0000", seenUTC: "t"),
        ]).write(to: harness.layout.feedFloor)
        let feed = String(decoding: harness.transport.feed, as: UTF8.self)
        harness.transport.feed = Data(feed.replacingOccurrences(
            of: "<item>", with: "<item><title>x</title><sparkle:version>unknown</sparkle:version>"
                + "<enclosure url=\"https://updates.example.com/u.zip\" length=\"1\" sparkle:edSignature=\"c2ln\"/></item><item>"
        ).utf8)
        await harness.offer.check()
        XCTAssertTrue(harness.offer.note.hasPrefix(
            "refused: the feed's newest build is 20261212.1200, older than build 20261231.0000"
        ), harness.offer.note)
    }

    /// A journal whose health check was already armed, and whose new build already reported, is
    /// finished without arming again, which would replace the armed time and delete the report.
    func testARecoveryAfterArmingKeepsTheReportAndItsTime() throws {
        let layout = try installedLayout()
        let armedAt = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armedAt) { _ in nil })
        let report = HealthReport(build: "2", menubarUTC: "2027-01-15T08:00:04Z", daemonImports: nil,
                                  checksDryRun: nil, failures: [])
        UpdateHealth.write(report, in: layout)
        try JSONEncoder().encode(InstallIntent(fromBuild: "1", toBuild: "2", startedUTC: "t"))
            .write(to: layout.installIntent)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let outcome = installer.recover(arm: { _, _ in XCTFail("armed again"); return nil })
        XCTAssertEqual(outcome?.armed, false)
        XCTAssertEqual(UpdateHealth.report(in: layout), report)
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.armedUTC, ISO8601DateFormatter().string(from: armedAt))
        XCTAssertNil(installer.interruptedInstall())
    }

    /// A recovery that arms for a build this process is not relaunches into it, so the build
    /// that has to report is the one running.
    @MainActor
    func testARecoveryThatArmsForAnotherBuildRelaunches() async throws {
        let harness = try OfferHarness(test: self, preferences: [:], writesPending: true)
        let layout = harness.layout
        try makeBundle(layout.previousApp, build: "20261201.0000")
        try? FileManager.default.removeItem(at: layout.installedApp)
        try makeBundle(layout.installedApp, build: "20261212.1200")
        try JSONEncoder().encode(InstallIntent(fromBuild: "20261201.0000", toBuild: "20261212.1200", startedUTC: "t"))
            .write(to: layout.installIntent)
        XCTAssertTrue(harness.offer.recoverInterruptedInstall())
        XCTAssertEqual(harness.relaunched, [layout.installedApp])
        XCTAssertNil(UpdateHealth.report(in: layout), "this process is not the build that reports")
    }

    /// One probe stopped at its limit and the other answering false is a failure: the false is
    /// definite, and the stopped probe says nothing either way.
    func testADefiniteFailureBesideATimeoutIsAFailure() {
        let result = UpdateHealth.probe(app: URL(fileURLWithPath: "/tmp/Fixture/Downtimer.app"), python: "/p") {
            executable, _ in executable == "/p" ? 1 : UpdateHealth.stoppedAtLimit
        }
        XCTAssertEqual(result.daemonImports, false)
        XCTAssertNil(result.checksDryRun)
        XCTAssertTrue(result.timedOut)
        let pending = PendingHealth(
            fromBuild: "1", toBuild: "2", armedUTC: "2027-01-15T08:00:00Z", installedApp: "/tmp/Downtimer.app"
        )
        let report = HealthReport(
            build: "2", menubarUTC: "2027-01-15T08:00:04Z", daemonImports: result.daemonImports,
            checksDryRun: result.checksDryRun, failures: result.failures, timedOut: result.timedOut
        )
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: Date(timeIntervalSince1970: 1_800_000_010)),
            .unhealthy("the daemon did not import (exit 1); Downtimer Checks' dry run did not finish within 30s")
        )
    }

    /// The copy became this user's before the click: no prompt, no recorded answer, and the
    /// feed is read at once.
    @MainActor
    func testAHandoverWhoseCopyIsAlreadyTheUsersNeverPrompts() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], ownerID: 0)
        await harness.offer.check()
        XCTAssertTrue(harness.offer.handoverOffered)
        harness.ownerID = OfferHarness.userID
        await harness.offer.handOver()
        XCTAssertEqual(harness.elevated, [])
        XCTAssertNil(UpdateHandover.read(harness.defaults))
        XCTAssertEqual(harness.transport.fetches, 1)
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
    }

    /// launchd's copy exits for KeepAlive. A copy opened by hand kickstarts launchd's menubar job
    /// only when the job's running process, read by pid before the swap, runs the installed
    /// bundle's executable: `kickstart -k` restarts the job launchd registered, so a job running
    /// another copy would start that copy. No process, or a path that does not read, opens the
    /// installed bundle instead.
    func testAHandOpenedCopyKickstartsOnlyAJobRunningTheInstalledBundle() {
        let installed = URL(fileURLWithPath: "/Applications/Downtimer.app")
        func plan(_ program: String?, service: String? = nil) -> UpdateOffer.RelaunchPlan {
            UpdateOffer.relaunchPlan(serviceName: service, launchdExecutable: program, installed: installed)
        }
        XCTAssertEqual(plan(nil, service: AgentRegistration.menubarLabel), .exitForKeepAlive)
        XCTAssertEqual(plan("/Applications/Downtimer.app/Contents/MacOS/Downtimer"), .kickstartLaunchdCopy)
        XCTAssertEqual(plan("/Users/me/Downloads/Downtimer.app/Contents/MacOS/Downtimer"), .openNewCopy)
        XCTAssertEqual(plan("/Applications/Downtimer.app.old/Contents/MacOS/Downtimer"), .openNewCopy)
        XCTAssertEqual(plan("Contents/MacOS/Downtimer"), .openNewCopy, "a relative program proves nothing")
        XCTAssertEqual(plan("Downtimer"), .openNewCopy, "the bare name an SMAppService job's arguments hold")
        XCTAssertEqual(plan(nil), .openNewCopy, "not loaded: launchctl print exited 113")
        XCTAssertEqual(UpdateOffer.launchdPid(fromPrint: Self.measuredMenubarPrint), 4242)
    }

    /// A kickstart that fails falls back to opening the installed bundle, and this copy quits only
    /// once one of them reports success; when neither does, it keeps running and says why.
    func testAFailedKickstartOpensTheBundleAndQuitsOnlyOnSuccess() {
        let installed = URL(fileURLWithPath: "/Applications/Downtimer.app")
        var runs: [String] = []
        var terminated = 0
        var exited = 0
        func carry(_ plan: UpdateOffer.RelaunchPlan, statuses: [String: Int32]) -> String? {
            UpdateOffer.carryOut(
                plan, installed: installed,
                run: { executable, _ in
                    runs.append(executable)
                    return statuses[executable] ?? 0
                },
                terminate: { terminated += 1 }, exitForKeepAlive: { exited += 1 }
            )
        }
        XCTAssertNil(carry(.kickstartLaunchdCopy, statuses: [:]))
        XCTAssertEqual(runs, ["/bin/launchctl"])
        XCTAssertEqual(terminated, 1)
        runs = []
        terminated = 0
        XCTAssertNil(carry(.kickstartLaunchdCopy, statuses: ["/bin/launchctl": 113]))
        XCTAssertEqual(runs, ["/bin/launchctl", "/usr/bin/open"])
        XCTAssertEqual(terminated, 1)
        runs = []
        terminated = 0
        let kept = carry(.kickstartLaunchdCopy, statuses: ["/bin/launchctl": 113, "/usr/bin/open": 1])
        XCTAssertEqual(terminated, 0, "nothing started the new build, so this copy keeps running")
        XCTAssertTrue(kept?.contains("launchctl kickstart exited 113") == true, kept ?? "")
        XCTAssertTrue(kept?.contains("open -n exited 1") == true, kept ?? "")
        runs = []
        XCTAssertNotNil(carry(.openNewCopy, statuses: ["/usr/bin/open": 1]))
        XCTAssertEqual(runs, ["/usr/bin/open"])
        XCTAssertEqual(terminated, 0)
        XCTAssertNil(carry(.exitForKeepAlive, statuses: [:]))
        XCTAssertEqual(exited, 1)
    }

    /// Another process holding the update directory's lock defers an install and a withdrawal,
    /// so neither acts on what it read before that process changed the directory.
    @MainActor
    func testTheDirectoryLockDefersAnInstallAndAWithdrawal() async throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let handle = open(layout.directoryLock.path, O_CREAT | O_RDWR, 0o644)
        XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0)
        defer { close(handle) }
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(
            installer.install(signing: acceptAll, arm: { _, _ in nil }), .deferred("another update step holds update.lock")
        )
        XCTAssertEqual(build(at: layout.installedApp), "1")
        let stager = UpdateStager(
            layout: layout, lockDirectory: lockDirectory, publicKey: Self.rfcPublic, runningBuild: "1",
            system: ProcessInfo.processInfo.operatingSystemVersion, signing: acceptAll,
            transport: FakeTransport(feed: Data(Self.feed(items: []).utf8), archive: Data()),
            unpack: { _, _ in }
        )
        let outcome = await stager.stage(feedURL: URL(string: "https://updates.example.com/index.xml")!)
        XCTAssertEqual(outcome, .current(
            "no newer build; what the feed lists is not recorded, and nothing it stopped listing is withdrawn, until the next look: another update step holds update.lock"
        ))
        XCTAssertEqual(build(at: layout.stagedApp), "2")
    }

    func testTheJudgementWaitsForProbesAndFailsOnEither() {
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        let pending = PendingHealth(
            fromBuild: "1", toBuild: "2", armedUTC: ISO8601DateFormatter().string(from: armed),
            installedApp: "/tmp/Downtimer.app"
        )
        var report = HealthReport(
            build: "2", menubarUTC: ISO8601DateFormatter().string(from: armed.addingTimeInterval(4)),
            daemonImports: nil, checksDryRun: nil, failures: []
        )
        XCTAssertEqual(UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(20)), .waiting)
        // Both probes may each take their whole limit after the menubar: still waiting then.
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(4 + 60)),
            .waiting
        )
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(4 + 91)),
            .timedOut("build 2's probes did not finish within 90s of its menubar")
        )
        report.daemonImports = true
        report.checksDryRun = false
        report.failures = ["Downtimer Checks' dry run exited 1"]
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(20)),
            .unhealthy("Downtimer Checks' dry run exited 1")
        )
        let late = HealthReport(
            build: "2", menubarUTC: ISO8601DateFormatter().string(from: armed.addingTimeInterval(45)),
            daemonImports: true, checksDryRun: true, failures: []
        )
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: late, now: armed.addingTimeInterval(50)),
            .timedOut("build 2's menubar came up after 30s")
        )
    }

    func testTheProbesImportTheDaemonAndDryRunTheChecksApp() {
        let app = URL(fileURLWithPath: "/tmp/Fixture/Downtimer.app")
        var asked: [[String]] = []
        let result = UpdateHealth.probe(app: app, python: "/fixture/python") { executable, arguments in
            asked.append([executable] + arguments)
            return executable.hasSuffix("DowntimerChecks") ? 1 : 0
        }
        XCTAssertEqual(result.daemonImports, true)
        XCTAssertEqual(result.checksDryRun, false)
        XCTAssertEqual(result.failures, ["Downtimer Checks' dry run exited 1"])
        XCTAssertEqual(asked.last, [
            app.appendingPathComponent(AppIdentity.checksBundleProgram).path, "--run-checks", "--help",
        ])
        XCTAssertEqual(asked.first?.last, app.appendingPathComponent("Contents/Resources/daemon").path)
    }

    // MARK: - Preferences and the offer

    func testAutoRestartIsOffByDefault() {
        let preferences = UpdatePreferences.read(FakePreferences([
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ]))
        XCTAssertFalse(preferences.autoRestart)
        XCTAssertNil(preferences.refusal)
        XCTAssertEqual(
            UpdatePreferences.read(FakePreferences([:])).refusal, "no UpdateFeedURL is set"
        )
    }

    /// The sealed feed is the last layer: any preference, a profile's or the user's, takes
    /// precedence, a blank preference falls back to it, and `UpdatesDisabled` still refuses.
    func testTheSealedFeedIsUsedOnlyWhenNoPreferenceSetsOne() {
        let sealed = "https://nightly.example.com/index.xml"
        let user = "https://user.example.com/index.xml"
        let profile = "https://profile.example.com/index.xml"
        XCTAssertEqual(
            UpdatePreferences.read(FakePreferences([:]), sealedFeedURL: sealed).feedURL?.absoluteString,
            sealed
        )
        XCTAssertNil(UpdatePreferences.read(FakePreferences([:]), sealedFeedURL: sealed).refusal)
        XCTAssertEqual(
            UpdatePreferences.read(
                FakePreferences([UpdatePreferences.feedURLKey: user]), sealedFeedURL: sealed
            ).feedURL?.absoluteString,
            user
        )
        XCTAssertEqual(
            UpdatePreferences.read(
                FakePreferences([UpdatePreferences.feedURLKey: profile], forced: [UpdatePreferences.feedURLKey]),
                sealedFeedURL: sealed
            ).feedURL?.absoluteString,
            profile
        )
        XCTAssertEqual(
            UpdatePreferences.read(
                FakePreferences([UpdatePreferences.feedURLKey: "  "]), sealedFeedURL: sealed
            ).feedURL?.absoluteString,
            sealed,
            "a blank preference is unset"
        )
        let disabled = UpdatePreferences.read(
            FakePreferences([UpdatePreferences.disabledKey: true]), sealedFeedURL: sealed
        )
        XCTAssertEqual(disabled.refusal, "turned off")
        let forcedOff = UpdatePreferences.read(
            FakePreferences([UpdatePreferences.disabledKey: true], forced: [UpdatePreferences.disabledKey]),
            sealedFeedURL: sealed
        )
        XCTAssertEqual(forcedOff.refusal, "turned off by a configuration profile")
    }

    /// An empty sealed feed is the build without `UPDATE_FEED_URL`: nothing changes.
    func testAnEmptySealedFeedLeavesTheUpdaterUnconfigured() {
        for sealed in [nil, "", " "] as [String?] {
            XCTAssertEqual(
                UpdatePreferences.read(FakePreferences([:]), sealedFeedURL: sealed).refusal,
                "no UpdateFeedURL is set"
            )
        }
    }

    /// Through the offer: the sealed feed alone is read, and a user's feed replaces it.
    @MainActor
    func testTheOfferReadsTheSealedFeedUnlessAPreferenceNamesAnother() async throws {
        let sealed = "https://nightly.example.com/index.xml"
        let alone = try OfferHarness(test: self, preferences: [:], sealedFeedURL: sealed)
        await alone.offer.check()
        XCTAssertEqual(alone.transport.fetchedURLs.map(\.absoluteString), [sealed])
        XCTAssertTrue(alone.offer.isStaged, alone.offer.note)
        try FileManager.default.removeItem(at: root)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let user = "https://user.example.com/index.xml"
        let overridden = try OfferHarness(
            test: self, preferences: [UpdatePreferences.feedURLKey: user], sealedFeedURL: sealed
        )
        await overridden.offer.check()
        XCTAssertEqual(overridden.transport.fetchedURLs.map(\.absoluteString), [user])
        try FileManager.default.removeItem(at: root)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let off = try OfferHarness(
            test: self, preferences: [UpdatePreferences.disabledKey: true], sealedFeedURL: sealed
        )
        await off.offer.check()
        XCTAssertEqual(off.transport.fetches, 0)
        XCTAssertEqual(off.offer.note, "updater idle: turned off")
    }

    @MainActor
    func testAStagedBuildWaitsForAClickWhenAutoRestartIsUnset() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        XCTAssertEqual(harness.offer.stagedVersion, "0.2.0")
        XCTAssertEqual(harness.relaunched, [])
        XCTAssertEqual(build(at: harness.layout.installedApp), "20261201.0000")
        harness.offer.restart()
        XCTAssertEqual(harness.relaunched, [harness.layout.installedApp])
        XCTAssertEqual(harness.armed, ["20261201.0000 -> 20261212.1200"])
        XCTAssertEqual(build(at: harness.layout.installedApp), "20261212.1200")
    }

    @MainActor
    func testAutoRestartWhenSetRestartsOnlyWhileNothingIsBusy() async throws {
        let preferences: [String: Any] = [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
            UpdatePreferences.autoRestartKey: true,
        ]
        let busy = try OfferHarness(test: self, preferences: preferences, busy: true)
        await busy.offer.check()
        XCTAssertTrue(busy.offer.isStaged)
        XCTAssertEqual(busy.relaunched, [])
        try FileManager.default.removeItem(at: root)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        let idle = try OfferHarness(test: self, preferences: preferences)
        await idle.offer.check()
        XCTAssertEqual(idle.relaunched, [idle.layout.installedApp])
    }

    @MainActor
    func testAProfileThatDisablesUpdatesStagesNothingAndOffersNothing() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
            UpdatePreferences.disabledKey: true,
        ], forced: [UpdatePreferences.disabledKey])
        // A build staged before the profile arrived is not offered either.
        try stage(build: "20261212.1200", in: harness.layout)
        harness.offer.refresh()
        XCTAssertFalse(harness.offer.isStaged)
        await harness.offer.check()
        XCTAssertEqual(harness.transport.fetches, 0)
        XCTAssertFalse(harness.offer.isStaged)
        XCTAssertEqual(harness.offer.note, "updater idle: turned off by a configuration profile")
        harness.offer.restart()
        XCTAssertEqual(harness.relaunched, [])
    }

    @MainActor
    func testAnArmingFailurePutsTheInstallBack() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], armFailure: "launchctl bootstrap exited 5")
        await harness.offer.check()
        harness.offer.restart()
        XCTAssertEqual(harness.relaunched, [])
        XCTAssertEqual(build(at: harness.layout.installedApp), "20261201.0000")
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
    }

    /// A staged build the feed stops listing is deleted at the next look and no longer offered.
    @MainActor
    func testAStagedBuildWithdrawnFromTheFeedIsDeletedAndNotOffered() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        harness.transport.feed = Data(Self.feed(items: []).utf8)
        await harness.offer.check()
        XCTAssertFalse(harness.offer.isStaged)
        XCTAssertEqual(
            harness.offer.note, "current: no newer build; deleted build 20261212.1200, which the feed no longer lists"
        )
        XCTAssertFalse(FileManager.default.fileExists(atPath: harness.layout.stagedApp.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: harness.layout.stagedRecord.path))
    }

    /// A feed whose newest build is older than one a feed listed here before is refused, so an
    /// older copy of the feed cannot offer an older signed build; a staged build it does not list
    /// is still withdrawn. A feed back at the floor or past it is believed again.
    @MainActor
    func testAFeedOlderThanOneSeenBeforeIsRefused() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let current = harness.transport.feed
        await harness.offer.check()
        XCTAssertEqual(
            UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
                .feedFloors()["https://updates.example.com/index.xml"]?.build, "20261212.1200"
        )
        harness.transport.feed = Data(Self.feed(items: [
            Self.item(build: "20261205.0000", length: 15, signature: "c2ln"),
        ]).utf8)
        await harness.offer.check()
        XCTAssertFalse(harness.offer.isStaged)
        XCTAssertTrue(harness.offer.note.hasPrefix(
            "refused: the feed's newest build is 20261205.0000, older than build 20261212.1200, whose archive verified from this feed at "
        ), harness.offer.note)
        XCTAssertTrue(harness.offer.note.hasSuffix("; deleted build 20261212.1200, which the feed no longer lists"))
        harness.transport.feed = current
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
    }

    /// The hand-over asks again just before the prompt: management or a profile that arrived
    /// after the offer appeared means no administrator prompt and no chown.
    @MainActor
    func testTheHandoverIsAskedAgainBeforeThePrompt() async throws {
        let preferences: [String: Any] = [UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml"]
        let managed = try OfferHarness(test: self, preferences: preferences, ownerID: 0)
        await managed.offer.check()
        XCTAssertTrue(managed.offer.handoverOffered)
        managed.management = .managed("it is enrolled in MDM")
        await managed.offer.handOver()
        XCTAssertEqual(managed.elevated, [])
        XCTAssertFalse(managed.offer.handoverOffered)
        XCTAssertEqual(
            managed.offer.note, "updater idle: this copy is owned by root and this Mac is managed: it is enrolled in MDM"
        )
        XCTAssertNil(UpdateHandover.read(managed.defaults), "nothing was answered")
        let disabled = try OfferHarness(test: self, preferences: preferences, ownerID: 0)
        await disabled.offer.check()
        XCTAssertTrue(disabled.offer.handoverOffered)
        disabled.defaults.set(true, forKey: UpdatePreferences.disabledKey)
        await disabled.offer.handOver()
        XCTAssertEqual(disabled.elevated, [])
        XCTAssertEqual(disabled.offer.note, "updater idle: turned off")
    }

    // MARK: - A root-owned copy and the one-time hand-over

    /// Asked before the feed: a copy that cannot be swapped downloads nothing, and the offer
    /// appears. Declined, it is recorded and never made again, and management is not asked again.
    @MainActor
    func testARootOwnedCopyIsOfferedOnceBeforeAnyDownloadAndADeclineIsFinal() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], ownerID: 0)
        await harness.offer.check()
        XCTAssertEqual(harness.transport.fetches, 0, "nothing is fetched for a root-owned copy")
        XCTAssertTrue(harness.offer.handoverOffered, harness.offer.note)
        XCTAssertEqual(
            harness.offer.note, "updater idle: this copy is owned by root; offering once to hand it to o'neil"
        )
        XCTAssertFalse(FileManager.default.fileExists(atPath: harness.layout.directory.path))
        await harness.offer.handOver()
        XCTAssertEqual(harness.elevated.count, 1)
        XCTAssertFalse(harness.offer.handoverOffered)
        XCTAssertEqual(UpdateHandover.read(harness.defaults)?.answer, .declined)
        XCTAssertEqual(UpdateHandover.read(harness.defaults)?.path, harness.layout.installedApp.path)
        await harness.offer.check()
        XCTAssertFalse(harness.offer.handoverOffered, "offered once")
        // Once for the offer, once more just before the prompt, and never after the answer.
        XCTAssertEqual(harness.managementAsks, 2)
        XCTAssertEqual(harness.transport.fetches, 0)
        XCTAssertTrue(harness.offer.note.hasPrefix(
            "updater idle: this copy is owned by root, and the one-time offer to hand it to o'neil was declined at "
        ), harness.offer.note)
        await harness.offer.handOver()
        XCTAssertEqual(harness.elevated.count, 1, "no second prompt")
    }

    /// Accepted, the copy is the user's and the feed is read at once; the script is the chown.
    @MainActor
    func testAHandoverThatWorksIsRecordedAndStagesStraightAway() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], ownerID: 0)
        harness.elevation = .done
        harness.ownerAfterElevation = OfferHarness.userID
        await harness.offer.check()
        await harness.offer.handOver()
        let app = harness.layout.installedApp.path
        XCTAssertEqual(harness.elevated, [
            "do shell script \"/usr/sbin/chown -R 'o'\\\\''neil:staff' \(app)\" with prompt "
                + "\"\(UpdateHandover.prompt(user: "o'neil"))\" with administrator privileges",
        ])
        XCTAssertEqual(UpdateHandover.read(harness.defaults)?.answer, .done)
        XCTAssertEqual(harness.transport.fetches, 1)
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
    }

    /// A prompt that reports success while the copy is still root's is a failure, and final.
    @MainActor
    func testAHandoverThatLeavesTheCopyRootsIsAFailureAndFinal() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], ownerID: 0)
        harness.elevation = .done
        await harness.offer.check()
        await harness.offer.handOver()
        let record = try XCTUnwrap(UpdateHandover.read(harness.defaults))
        XCTAssertEqual(record.answer, .failed)
        XCTAssertEqual(record.detail, "the copy is owned by uid 0 afterwards")
        XCTAssertEqual(harness.transport.fetches, 0)
        await harness.offer.check()
        XCTAssertFalse(harness.offer.handoverOffered)
    }

    /// Managed, or management unknown: no offer, no download, and the note says which.
    @MainActor
    func testAManagedOrUnknownMacIsNeverOfferedTheHandover() async throws {
        let preferences: [String: Any] = [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ]
        let managed = try OfferHarness(test: self, preferences: preferences, ownerID: 0)
        managed.management = .managed("it is enrolled in MDM")
        await managed.offer.check()
        XCTAssertFalse(managed.offer.handoverOffered)
        XCTAssertEqual(managed.transport.fetches, 0)
        XCTAssertEqual(
            managed.offer.note,
            "updater idle: this copy is owned by root and this Mac is managed: it is enrolled in MDM"
        )
        let unknown = try OfferHarness(test: self, preferences: preferences, ownerID: 0)
        unknown.management = .unknown("profiles status -type enrollment did not answer")
        await unknown.offer.check()
        XCTAssertFalse(unknown.offer.handoverOffered)
        XCTAssertEqual(unknown.transport.fetches, 0)
        XCTAssertTrue(unknown.offer.note.contains("whether this Mac is managed is unknown"))
        await unknown.offer.handOver()
        XCTAssertEqual(unknown.elevated, [], "no prompt without an offer")
    }

    /// A standard user cannot write `/Applications`: refused before any download, with no offer,
    /// since handing the bundle over would not make the folder writable.
    @MainActor
    func testARootOwnedCopyInAFolderThisUserCannotWriteIsNotOffered() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], ownerID: 0)
        let parent = harness.layout.installedApp.deletingLastPathComponent()
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: parent.path)
        defer {
            try? FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: parent.path)
        }
        await harness.offer.check()
        XCTAssertFalse(harness.offer.handoverOffered)
        XCTAssertEqual(harness.managementAsks, 0)
        XCTAssertEqual(harness.transport.fetches, 0)
        XCTAssertTrue(harness.offer.note.contains("is not writable by this user"), harness.offer.note)
    }

    /// Every signal, read through fakes, in its order; an unreadable enrollment is unknown.
    func testManagementIsAnyOfFourSignalsAndAnUnreadableEnrollmentIsUnknown() {
        let measured = """
            Enrolled via DEP: Yes
            MDM enrollment: Yes (User Approved)
            MDM server: https://mdm.example.com/connect/
            """
        let none: (String) -> Bool = { _ in false }
        func assess(
            defaults: FakePreferences = FakePreferences([:]), files: @escaping (String) -> Bool = none,
            _ answer: (Int32, String)?
        ) -> UpdateManagement.Verdict {
            UpdateManagement.assess(defaults: defaults, fileExists: files, enrollment: {
                answer.map { (status: $0.0, output: $0.1) }
            })
        }
        let unenrolled = (Int32(0), "Enrolled via DEP: No\nMDM enrollment: No\n")
        XCTAssertEqual(assess(unenrolled), .unmanaged)
        XCTAssertEqual(assess((0, measured)), .managed("it is enrolled in MDM"))
        XCTAssertEqual(assess((0, "MDM enrollment: Yes\n")), .managed("it is enrolled in MDM"))
        XCTAssertEqual(
            assess(defaults: FakePreferences([:], forced: [UpdatePreferences.feedURLKey]), unenrolled),
            .managed("UpdateFeedURL is set by a configuration profile")
        )
        XCTAssertEqual(
            assess(files: { $0 == "/Library/Managed Installs" }, unenrolled),
            .managed("munki is configured (/Library/Managed Installs)")
        )
        XCTAssertEqual(
            assess(files: { $0 == "/usr/local/jamf/bin/jamf" }, unenrolled),
            .managed("Jamf is installed (/usr/local/jamf/bin/jamf)")
        )
        XCTAssertEqual(assess(nil), .unknown("profiles status -type enrollment did not answer"))
        XCTAssertEqual(assess((1, "MDM enrollment: No")), .unknown("profiles status -type enrollment did not answer"))
        XCTAssertEqual(
            assess((0, "MDM enrollment: Maybe\n")),
            .unknown("profiles status -type enrollment printed no MDM enrollment: line")
        )
        XCTAssertEqual(assess((0, "")), .unknown("profiles status -type enrollment printed no MDM enrollment: line"))
    }

    /// Each word quoted for the shell, and the whole command an AppleScript literal whose quotes
    /// and backslashes cannot end the string: a path off the disk can hold all of them.
    func testTheHandoverCommandQuotesEveryValue() {
        let bundle = URL(fileURLWithPath: "/Applications/A \"b\" \\c $(touch x)'d.app")
        let command = UpdateHandover.command(user: "pat", bundle: bundle)
        XCTAssertEqual(
            command, "/usr/sbin/chown -R pat:staff '/Applications/A \"b\" \\c $(touch x)'\\''d.app'"
        )
        XCTAssertEqual(
            UpdateHandover.literal(command),
            "\"/usr/sbin/chown -R pat:staff '/Applications/A \\\"b\\\" \\\\c $(touch x)'\\\\''d.app'\""
        )
    }

    /// `UpdatesDisabled` set after a build was staged: the next check deletes the staged copy and
    /// says so, and the copy kept for rollback stays. Launch with it set does the same.
    @MainActor
    func testTurningUpdatesOffDeletesTheStagedBuildAndKeepsThePrevious() async throws {
        for viaStart in [false, true] {
            try? FileManager.default.removeItem(at: root)
            try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
            let harness = try OfferHarness(test: self, preferences: [
                UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
                UpdatePreferences.disabledKey: true,
            ])
            try stage(build: "20261212.1200", in: harness.layout)
            try makeBundle(harness.layout.previousApp, build: "20261101.0000")
            if viaStart { harness.offer.start() } else { await harness.offer.check() }
            let files = FileManager.default
            XCTAssertFalse(files.fileExists(atPath: harness.layout.stagedApp.path), "start: \(viaStart)")
            XCTAssertFalse(files.fileExists(atPath: harness.layout.stagedRecord.path))
            XCTAssertEqual(build(at: harness.layout.previousApp), "20261101.0000")
            XCTAssertTrue(harness.logged.contains(
                "Downtimer: update: deleted build 20261212.1200, staged before updates were turned off"
            ), "\(harness.logged)")
            XCTAssertEqual(harness.offer.note, "updater idle: turned off")
            XCTAssertEqual(harness.transport.fetches, 0)
        }
    }

    // MARK: - Round 3: a pending check has a watcher, and nothing replaces what it rolls back to

    /// A pending record is not proof of a watcher: `arm` writes it before the bootstrap, and the
    /// job lasts one login. The watcher is started when none runs and nothing when one runs or
    /// nothing is pending. With no final report, the attempt is armed again from now, so a
    /// logout inside the check does not time out a build that never had its chance; a final
    /// report keeps its record and time. With no executable in `previous/`, it says so.
    func testAPendingRecordWithoutAWatcherGetsOne() throws {
        let layout = try installedLayout()
        var launched: [URL] = []
        let launch: (URL) -> String? = { plist in launched.append(plist); return nil }
        XCTAssertNil(UpdateHealth.ensureWatcher(layout: layout, isRunning: { false }, launch: launch))
        XCTAssertEqual(launched, [], "nothing is pending")
        let armedAt = Date(timeIntervalSince1970: 1_800_000_000)
        let later = armedAt.addingTimeInterval(3_600)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armedAt) { _ in nil })
        try FileManager.default.removeItem(at: layout.rollbackAgent)
        XCTAssertNil(UpdateHealth.ensureWatcher(layout: layout, isRunning: { true }, launch: launch))
        XCTAssertEqual(launched, [], "a watcher runs")
        UpdateHealth.write(HealthReport(build: "2", menubarUTC: "2027-01-15T08:00:04Z", daemonImports: nil,
                                        checksDryRun: nil, failures: []), in: layout)
        XCTAssertNil(UpdateHealth.ensureWatcher(layout: layout, isRunning: { false }, launch: launch, now: later))
        XCTAssertEqual(launched, [layout.rollbackAgent])
        XCTAssertTrue(FileManager.default.fileExists(atPath: layout.rollbackAgent.path))
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.armedUTC, ISO8601DateFormatter().string(from: later),
                       "an unfinished attempt is armed again from now")
        XCTAssertNil(UpdateHealth.report(in: layout), "and reports again")
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.fromBuild, "1")
        let final = HealthReport(build: "2", menubarUTC: ISO8601DateFormatter().string(from: later),
                                 daemonImports: true, checksDryRun: false, failures: ["exit 1"])
        UpdateHealth.write(final, in: layout)
        XCTAssertNil(UpdateHealth.ensureWatcher(
            layout: layout, isRunning: { false }, launch: launch, now: later.addingTimeInterval(3_600)
        ))
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.armedUTC, ISO8601DateFormatter().string(from: later),
                       "a final report is judged as it stands")
        XCTAssertEqual(UpdateHealth.report(in: layout), final)
        XCTAssertEqual(
            UpdateHealth.ensureWatcher(layout: layout, isRunning: { false }) { _ in "launchctl bootstrap exited 5" },
            "launchctl bootstrap exited 5"
        )
        try FileManager.default.removeItem(at: layout.previousApp.appendingPathComponent("Contents/MacOS/Downtimer"))
        XCTAssertEqual(
            UpdateHealth.ensureWatcher(layout: layout, isRunning: { false }, launch: launch),
            "previous/ has no Downtimer executable to roll back with"
        )
    }

    /// A recovery of an install whose check was armed before the crash starts that check's
    /// watcher, and keeps the journal for the next look when it cannot.
    func testARecoveryOfAnArmedInstallStartsItsWatcherOrKeepsTheJournal() throws {
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date()) { _ in nil })
        try JSONEncoder().encode(InstallIntent(fromBuild: "1", toBuild: "2", startedUTC: "t"))
            .write(to: layout.installIntent)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var asked = 0
        let failed = installer.recover(arm: { _, _ in XCTFail("armed again"); return nil }) {
            asked += 1
            return "launchctl bootstrap exited 5"
        }
        XCTAssertEqual(asked, 1)
        XCTAssertTrue(failed?.note.contains("could not be started") == true, failed?.note ?? "")
        XCTAssertNotNil(installer.interruptedInstall(), "the next look tries again")
        let started = installer.recover(arm: { _, _ in XCTFail("armed again"); return nil }) {
            asked += 1
            return nil
        }
        XCTAssertEqual(asked, 2)
        XCTAssertEqual(started?.armed, false)
        XCTAssertNil(installer.interruptedInstall())
    }

    /// At launch, a pending record that names the running build gets its watcher; one that
    /// names another build does not, since that build's own launch does it.
    @MainActor
    func testLaunchStartsTheWatcherOfThisBuildsPendingCheck() throws {
        let harness = try OfferHarness(test: self, preferences: [:])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        harness.offer.ensureWatcherIfPending()
        XCTAssertEqual(harness.watcherStarts, 0, "nothing is pending")
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261101.0000", toBuild: "20261212.1200", now: Date()
        ) { _ in nil })
        harness.offer.ensureWatcherIfPending()
        XCTAssertEqual(harness.watcherStarts, 0, "the pending check is another build's")
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000", now: Date()
        ) { _ in nil })
        harness.watcherFailure = "launchctl bootstrap exited 5"
        harness.offer.ensureWatcherIfPending()
        XCTAssertEqual(harness.watcherStarts, 1)
        XCTAssertTrue(harness.logged.last?.contains("launchctl bootstrap exited 5") == true, "\(harness.logged)")
    }

    /// The feed's build number is not signed: a signed archive listed under a higher number is
    /// refused by the bundle check and does not raise the floor, so the honest feed still stages.
    @MainActor
    func testAMisstatedBuildInTheFeedDoesNotRaiseTheFloor() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let honest = harness.transport.feed
        let key = try Curve25519.Signing.PrivateKey(rawRepresentation: Self.rfcSeed)
        let signature = try key.signature(for: harness.transport.archive).base64EncodedString()
        harness.transport.feed = Data(Self.feed(items: [Self.item(
            build: "99991231.0000", length: harness.transport.archive.count, signature: signature
        )]).utf8)
        await harness.offer.check()
        XCTAssertFalse(harness.offer.isStaged, harness.offer.note)
        XCTAssertTrue(harness.offer.note.contains("99991231.0000"), harness.offer.note)
        let installer = UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.feedFloors(), [:])
        harness.transport.feed = honest
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        XCTAssertEqual(installer.feedFloors()["https://updates.example.com/index.xml"]?.build, "20261212.1200")
    }

    /// While this build's health check is in flight, a look fetches nothing and stages nothing:
    /// staging would not touch `previous/`, but the install it leads to would.
    @MainActor
    func testNothingIsStagedWhileThisBuildsHealthCheckIsInFlight() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000", now: Date()
        ) { _ in nil })
        XCTAssertTrue(harness.offer.healthCheckInFlight)
        await harness.offer.check()
        XCTAssertEqual(harness.transport.fetches, 0)
        XCTAssertFalse(harness.offer.isStaged)
        XCTAssertTrue(harness.offer.note.contains("is in flight"), harness.offer.note)
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.stagedApp.path))
        // A record older than any watcher's lifetime no longer holds staging back.
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000",
            now: Date().addingTimeInterval(-UpdateHealth.watcherLifetime - 1), uptime: nil
        ) { _ in nil })
        XCTAssertFalse(harness.offer.healthCheckInFlight)
        await harness.offer.check()
        XCTAssertEqual(harness.transport.fetches, 1)
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
    }

    /// A second install while the installed build's check is in flight would empty `previous/`,
    /// the copy that check's watcher rolls back to; it is refused and nothing moves.
    func testASecondInstallWhileACheckIsInFlightIsRefused() throws {
        let layout = try stagedLayout(installed: "2", staged: "3")
        try makeBundle(layout.previousApp, build: "1")
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date()) { _ in nil })
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var armed = 0
        let outcome = installer.install(signing: acceptAll) { _, _ in armed += 1; return nil }
        guard case .failed(let why) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertTrue(why.contains("is in flight"), why)
        XCTAssertEqual(armed, 0)
        XCTAssertEqual(build(at: layout.previousApp), "1")
        XCTAssertEqual(build(at: layout.installedApp), "2")
        XCTAssertEqual(build(at: layout.stagedApp), "3")
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.toBuild, "2")
    }

    /// A withdrawal that finds `update.lock` held past its wait writes nothing, since
    /// `withdrawn.json` is written only under the lock; the next look with the lock free deletes
    /// the build, and a feed that lists a remembered build again lifts it.
    @MainActor
    func testABusyWithdrawalWritesNothingUntilTheLockIsFree() async throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let handle = open(layout.directoryLock.path, O_CREAT | O_RDWR, 0o644)
        XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0)
        func stager(_ builds: [String]) -> UpdateStager {
            UpdateStager(
                layout: layout, lockDirectory: lockDirectory, publicKey: Self.rfcPublic, runningBuild: "1",
                system: ProcessInfo.processInfo.operatingSystemVersion, signing: acceptAll,
                transport: FakeTransport(
                    feed: Data(Self.feed(items: builds.map { Self.item(build: $0, length: 1, signature: "c2ln") }).utf8),
                    archive: Data()
                ),
                unpack: { _, _ in }
            )
        }
        let feedURL = URL(string: "https://updates.example.com/index.xml")!
        _ = await stager([]).stage(feedURL: feedURL)
        close(handle)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.withdrawnBuilds(), [], "nothing is written outside the lock")
        XCTAssertEqual(build(at: layout.stagedApp), "2", "the deletion waited")
        _ = await stager([]).stage(feedURL: feedURL)
        XCTAssertNil(installer.stagedRecord(), "deleted once the lock is free")
        installer.writeWithdrawn(["2"])
        _ = await stager(["2"]).stage(feedURL: feedURL)
        XCTAssertEqual(installer.withdrawnBuilds(), [])
    }

    /// The offer hides a remembered withdrawal.
    @MainActor
    func testARememberedWithdrawalIsNotOffered() throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        try FileManager.default.createDirectory(at: harness.layout.directory, withIntermediateDirectories: true)
        try stage(build: "20261212.1200", in: harness.layout)
        harness.offer.refresh()
        XCTAssertTrue(harness.offer.isStaged)
        UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory).writeWithdrawn(["20261212.1200"])
        harness.offer.refresh()
        XCTAssertFalse(harness.offer.isStaged)
    }

    /// Turning updates off deletes the staged build only under `update.lock`: while another step
    /// holds it, the build stays and the log says the deletion waits.
    @MainActor
    func testTheDiscardOfATurnedOffBuildWaitsForTheDirectoryLock() throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
            UpdatePreferences.disabledKey: true,
        ])
        try FileManager.default.createDirectory(at: harness.layout.directory, withIntermediateDirectories: true)
        try stage(build: "20261212.1200", in: harness.layout)
        let handle = open(harness.layout.directoryLock.path, O_CREAT | O_RDWR, 0o644)
        XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0)
        harness.offer.start()
        close(handle)
        XCTAssertEqual(build(at: harness.layout.stagedApp), "20261212.1200")
        XCTAssertTrue(FileManager.default.fileExists(atPath: harness.layout.stagedRecord.path))
        XCTAssertTrue(harness.logged.contains(
            "Downtimer: update: build 20261212.1200, staged before updates were turned off, is not deleted "
                + "yet: another update step holds update.lock"
        ), "\(harness.logged)")
    }

    /// Each download gets its own folder under `incoming/`, so one attempt never deletes
    /// another's archive.
    @MainActor
    func testADownloadLeavesAnotherAttemptsFolderAlone() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let other = harness.layout.incoming.appendingPathComponent("other-attempt")
        try FileManager.default.createDirectory(at: other, withIntermediateDirectories: true)
        try Data("half an archive".utf8).write(to: other.appendingPathComponent("archive.zip"))
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        XCTAssertEqual(try FileManager.default.contentsOfDirectory(atPath: harness.layout.incoming.path), ["other-attempt"])
        XCTAssertTrue(FileManager.default.fileExists(atPath: other.appendingPathComponent("archive.zip").path))
    }

    /// No interpreter to import the daemon with says nothing about the build: the probes answer
    /// unknown, and the report is judged on its menubar alone.
    func testAMissingInterpreterIsNotProbedAndJudgedOnTheMenubar() {
        var ran: [String] = []
        let result = UpdateHealth.probe(app: URL(fileURLWithPath: "/tmp/Fixture/Downtimer.app"), python: nil) {
            executable, _ in ran.append(executable); return 0
        }
        XCTAssertNil(result.daemonImports)
        XCTAssertNil(result.checksDryRun)
        XCTAssertFalse(result.timedOut)
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        let formatter = ISO8601DateFormatter()
        let pending = PendingHealth(
            fromBuild: "1", toBuild: "2", armedUTC: formatter.string(from: armed), installedApp: "/tmp/Downtimer.app"
        )
        var report = HealthReport(
            build: "2", menubarUTC: formatter.string(from: armed.addingTimeInterval(4)),
            daemonImports: nil, checksDryRun: nil, failures: result.failures
        )
        report.unprobed = true
        XCTAssertEqual(UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(10)), .healthy)
    }

    /// Cancelling the task that awaits a download cancels its URLSession task: the await ends at
    /// once rather than when a stalled server gives up.
    func testCancellingADownloadCancelsItsTransfer() async throws {
        let script = root.appendingPathComponent("stall.py")
        try Data("""
        import socket, sys, time
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        print("port %d" % server.getsockname()[1], flush=True)
        connection, _ = server.accept()
        connection.recv(65536)
        connection.sendall(b"HTTP/1.1 200 OK\\r\\nContent-Length: 1000000\\r\\n\\r\\n" + b"x" * 10)
        time.sleep(30)

        """.utf8).write(to: script)
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-I", script.path]
        let output = Pipe()
        server.standardOutput = output
        server.standardError = FileHandle.nullDevice
        try server.run()
        defer { server.terminate() }
        let port = try XCTUnwrap(Self.servedPort(output.fileHandleForReading))
        let destination = root.appendingPathComponent("stalled.zip")
        let download = Task {
            try await URLSessionTransport().download(
                URL(string: "http://127.0.0.1:\(port)/a.zip")!, to: destination, maximumBytes: 1_000_000
            )
        }
        try await Task.sleep(nanoseconds: 500_000_000)
        let cancelled = Date()
        download.cancel()
        let result = await download.result
        let seconds = Date().timeIntervalSince(cancelled)
        if case .success = result { XCTFail("a cancelled download finished") }
        XCTAssertLessThan(seconds, 5, "the transfer went on after the task was cancelled")
    }

    // MARK: - Round 4: records belong to their attempt, verdicts are durable, refused stays refused

    /// The rollback removes this attempt's records under the locks, before it relaunches: once
    /// the locks are released another copy may install and arm, and the old watcher must not
    /// delete that attempt's pending record.
    func testARollbackRemovesOnlyItsOwnRecordsBeforeItRelaunches() throws {
        let layout = try installedLayout()
        let armedAt = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armedAt) { _ in nil })
        UpdateHealth.write(HealthReport(
            build: "2", menubarUTC: ISO8601DateFormatter().string(from: armedAt.addingTimeInterval(3)),
            daemonImports: false, checksDryRun: true, failures: ["the daemon did not import (exit 1)"]
        ), in: layout)
        let next = armedAt.addingTimeInterval(60)
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { armedAt.addingTimeInterval(5) },
            sleep: { _ in }, stopFailedCopies: {},
            relaunch: { _ in
                XCTAssertNil(UpdateHealth.pending(in: layout), "removed before the relaunch")
                // Another copy installs build 3 and arms it while this watcher relaunches.
                XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "3", now: next) { _ in nil })
            },
            uptime: { nil }
        )
        guard case .rolledBack = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.toBuild, "3", "the next attempt's record stays")
        XCTAssertTrue(FileManager.default.fileExists(atPath: layout.rollbackAgent.path))
    }

    /// Moving the new build back to `staged/` after an install was put back must work before the
    /// journal is finished: otherwise the new build sits only in `previous/`, which the next
    /// install empties. A `staged/` holding another build is replaced, since the old build is
    /// installed.
    func testARestageThatFailsKeepsTheJournalAndTheNewBuild() throws {
        let layout = try installedLayout(previous: false, installedBuild: "1")
        try makeBundle(layout.previousApp, build: "2")
        try JSONEncoder().encode(InstallIntent(fromBuild: "1", toBuild: "2", startedUTC: "t"))
            .write(to: layout.installIntent)
        let stagedFolder = layout.stagedApp.deletingLastPathComponent()
        try Data("a file where staged/ goes".utf8).write(to: stagedFolder)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let failed = installer.recover(arm: { _, _ in XCTFail("nothing to arm"); return nil })
        XCTAssertTrue(failed?.note.contains("could not be moved back to staged/") == true, failed?.note ?? "")
        XCTAssertNotNil(installer.interruptedInstall(), "the next look tries again")
        XCTAssertEqual(build(at: layout.previousApp), "2")
        try FileManager.default.removeItem(at: stagedFolder)
        try makeBundle(layout.stagedApp, build: "0")
        _ = installer.recover(arm: { _, _ in XCTFail("nothing to arm"); return nil })
        XCTAssertNil(installer.interruptedInstall())
        XCTAssertEqual(build(at: layout.stagedApp), "2")
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.previousApp.path))
    }

    /// The watcher believes a report's `unprobed` only when its own lookup finds no interpreter
    /// either: the lookup that decided it is the new build's code, and one that broke it would
    /// otherwise skip its probes on every Mac.
    func testAnUnprobedReportIsBelievedOnlyWhenTheWatcherFindsNoInterpreterEither() throws {
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        let formatter = ISO8601DateFormatter()
        let pending = PendingHealth(fromBuild: "1", toBuild: "2", armedUTC: formatter.string(from: armed),
                                    installedApp: "/tmp/Downtimer.app")
        var report = HealthReport(build: "2", menubarUTC: formatter.string(from: armed.addingTimeInterval(4)),
                                  daemonImports: nil, checksDryRun: nil, failures: [])
        report.unprobed = true
        let now = armed.addingTimeInterval(10)
        XCTAssertEqual(UpdateHealth.judge(pending: pending, report: report, now: now, watcherFindsInterpreter: false),
                       .healthy)
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: now, watcherFindsInterpreter: true),
            .unhealthy("build 2 found no interpreter for its probes, and build 1 finds one")
        )
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed) { _ in nil })
        UpdateHealth.write(report, in: layout)
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { now }, sleep: { _ in },
            stopFailedCopies: {}, relaunch: { _ in }, uptime: { nil }, findsInterpreter: { true }
        )
        guard case .rolledBack = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(UpdateInstaller(layout: layout, lockDirectory: lockDirectory).refusedBuilds(), ["2"])
    }

    /// The deadlines count awake time when the arming, the menubar and the watcher all know the
    /// system's uptime, which does not advance in sleep: a Mac that slept an hour between arming
    /// and the menubar is not timed out for it. Without them, the wall clock decides as before.
    func testTheDeadlinesCountAwakeTimeAcrossSleep() {
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        let formatter = ISO8601DateFormatter()
        var pending = PendingHealth(fromBuild: "1", toBuild: "2", armedUTC: formatter.string(from: armed),
                                    installedApp: "/tmp/Downtimer.app")
        pending.armedUptime = 1_000
        pending.bootSession = "boot-a"
        var report = HealthReport(build: "2", menubarUTC: formatter.string(from: armed.addingTimeInterval(3_605)),
                                  daemonImports: nil, checksDryRun: nil, failures: [])
        report.menubarUptime = 1_005
        report.bootSession = "boot-a"
        let now = armed.addingTimeInterval(3_640)
        XCTAssertEqual(UpdateHealth.judge(pending: pending, report: report, now: now, uptime: 1_040,
                                          bootSession: "boot-a"), .waiting)
        XCTAssertEqual(UpdateHealth.judge(pending: pending, report: report, now: now, uptime: 1_040,
                                          bootSession: "boot-b"), .timedOut("build 2's menubar came up after 30s"),
                       "another boot's uptime says nothing")
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: now, uptime: 1_005 + 91, bootSession: "boot-a"),
            .timedOut("build 2's probes did not finish within 90s of its menubar"), "awake time still runs out"
        )
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: now),
            .timedOut("build 2's menubar came up after 30s"), "wall clock without the uptime"
        )
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: nil, now: now, uptime: 1_020, bootSession: "boot-a"), .waiting,
            "no menubar yet, 20s awake"
        )
        // A restart resets the uptime below the arming's: the wall clock decides.
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: nil, now: now, uptime: 12, bootSession: "boot-a"),
            .timedOut("build 2's menubar did not come up within 30s")
        )
    }

    /// A look that selected from an older feed while another look staged something newer does
    /// not replace it: under `update.lock` the floor and the staged build are read again.
    @MainActor
    func testASlowLookDoesNotStageAnOlderBuildOverANewerOne() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        harness.transport.duringDownload = {
            try self.stage(build: "20261231.0000", in: layout)
            try JSONEncoder().encode([
                "https://updates.example.com/index.xml": FeedFloor(build: "20261231.0000", seenUTC: "t"),
            ]).write(to: layout.feedFloor)
        }
        await harness.offer.check()
        XCTAssertTrue(harness.offer.note.contains("verified from this feed meanwhile"), harness.offer.note)
        XCTAssertEqual(build(at: layout.stagedApp), "20261231.0000")
        // Again with no floor: the staged build alone stops it.
        for leftover in [layout.feedFloor, layout.stagedApp.deletingLastPathComponent(), layout.stagedRecord] {
            try? FileManager.default.removeItem(at: leftover)
        }
        harness.transport.duringDownload = {
            try self.stage(build: "20261231.0000", in: layout)
            try? FileManager.default.removeItem(at: layout.feedFloor)
        }
        await harness.offer.check()
        XCTAssertTrue(harness.offer.note.contains("was staged meanwhile"), harness.offer.note)
        XCTAssertEqual(build(at: layout.stagedApp), "20261231.0000")
    }

    /// A recovery that finds the check already armed and starts its watcher relaunches into the
    /// new build when this copy is the old one and the new one has not reported in full.
    @MainActor
    func testARecoveryThatFindsTheCheckArmedRelaunchesIntoTheNewBuild() throws {
        let harness = try OfferHarness(test: self, preferences: [:])
        let layout = harness.layout
        try makeBundle(layout.previousApp, build: "20261201.0000")
        try? FileManager.default.removeItem(at: layout.installedApp)
        try makeBundle(layout.installedApp, build: "20261212.1200")
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261201.0000", toBuild: "20261212.1200", now: Date()
        ) { _ in nil })
        func journal() throws {
            try JSONEncoder().encode(InstallIntent(fromBuild: "20261201.0000", toBuild: "20261212.1200",
                                                   startedUTC: "t")).write(to: layout.installIntent)
        }
        try journal()
        XCTAssertTrue(harness.offer.recoverInterruptedInstall())
        XCTAssertEqual(harness.watcherStarts, 1)
        XCTAssertEqual(harness.relaunched, [layout.installedApp])
        UpdateHealth.write(HealthReport(build: "20261212.1200", menubarUTC: "x", daemonImports: true,
                                        checksDryRun: true, failures: []), in: layout)
        try journal()
        XCTAssertTrue(harness.offer.recoverInterruptedInstall())
        XCTAssertEqual(harness.relaunched, [layout.installedApp], "a build that reported in full is judged")
    }

    /// A relaunch inside the check resumes probes a copy left unfinished, keeping the menubar
    /// time the attempt measured, instead of leaving a menubar-only report to time out.
    @MainActor
    func testARelaunchResumesUnfinishedProbes() async throws {
        let harness = try OfferHarness(test: self, preferences: [:])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000", now: Date()
        ) { _ in nil })
        let up = ISO8601DateFormatter().string(from: Date().addingTimeInterval(-5))
        UpdateHealth.write(HealthReport(build: "20261201.0000", menubarUTC: up, daemonImports: nil,
                                        checksDryRun: nil, failures: []), in: layout)
        harness.offer.reportHealthIfPending()
        let deadline = Date().addingTimeInterval(5)
        while UpdateHealth.report(in: layout)?.isFinal != true, Date() < deadline {
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        let report = UpdateHealth.report(in: layout)
        XCTAssertEqual(report?.isFinal, true, "\(String(describing: report))")
        XCTAssertEqual(report?.menubarUTC, up)
    }

    /// Nothing stages while any build's check is in flight, not only this build's: a copy still
    /// on the old build would stage the build being judged. A refused build is neither offered
    /// nor installed.
    @MainActor
    func testARefusedOrJudgedBuildIsNeitherStagedOfferedNorInstalled() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261201.0000", toBuild: "20261212.1200", now: Date()
        ) { _ in nil })
        await harness.offer.check()
        XCTAssertEqual(harness.transport.fetches, 0)
        XCTAssertTrue(harness.offer.note.contains("is in flight"), harness.offer.note)
        try FileManager.default.removeItem(at: layout.pendingHealth)
        try stage(build: "20261212.1200", in: layout)
        harness.offer.refresh()
        XCTAssertTrue(harness.offer.isStaged)
        try JSONEncoder().encode(["20261212.1200"]).write(to: layout.refusedRecord)
        harness.offer.refresh()
        XCTAssertFalse(harness.offer.isStaged)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }),
                       .failed("build 20261212.1200 failed its health check here"))
        XCTAssertEqual(build(at: layout.installedApp), "20261201.0000")
    }

    /// The verdict is written before the swap. One that cannot be written keeps the failed build
    /// in `previous/` rather than deleting it; one written before a swap that failed is not
    /// counted again when the watcher tries once more.
    func testTheRollbackVerdictIsWrittenBeforeTheSwapAndOnlyOnce() throws {
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date()) { _ in nil })
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        try FileManager.default.createDirectory(at: layout.refusedRecord, withIntermediateDirectories: true)
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        guard case .swapped(let note) = installer.rollBack(cause: .failed, attempt: attempt) else {
            return XCTFail("no rollback")
        }
        XCTAssertTrue(note?.contains("kept in previous/") == true, note ?? "")
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertEqual(build(at: layout.previousApp), "2", "the failed build is kept")

        try FileManager.default.removeItem(at: layout.refusedRecord)
        let second = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: second, fromBuild: "1", toBuild: "2", now: Date()) { _ in nil })
        let pending = try XCTUnwrap(UpdateHealth.pending(in: second))
        let applications = second.installedApp.deletingLastPathComponent()
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: applications.path)
        let blocked = installer.rollBack(cause: .timedOut, attempt: pending)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: applications.path)
        guard case .failed = blocked else { return XCTFail("the swap was meant to fail: \(blocked)") }
        XCTAssertEqual(installer.timedOutBuilds(), ["2"], "written before the swap")
        guard case .swapped = installer.rollBack(cause: .timedOut, attempt: pending) else {
            return XCTFail("no rollback")
        }
        XCTAssertEqual(installer.timedOutBuilds(), ["2"])
        XCTAssertEqual(installer.refusedBuilds(), [], "the same attempt is not counted twice")
        XCTAssertNil(UpdateHealth.pending(in: second))
    }

    /// A pending record armed further ahead than the clock skew allows does not hold updates off.
    func testAnArmedTimeFarInTheFutureIsNotInFlight() throws {
        let layout = try installedLayout()
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2",
                                      now: now.addingTimeInterval(60), uptime: nil) { _ in nil })
        XCTAssertNotNil(UpdateHealth.anyInFlight(layout: layout, now: now))
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2",
                                      now: now.addingTimeInterval(3_600), uptime: nil) { _ in nil })
        XCTAssertNil(UpdateHealth.anyInFlight(layout: layout, now: now))
    }

    /// A look sweeps `incoming/` folders and `previous-aside-` bundles older than any attempt
    /// can be, and leaves younger ones, which another process may be using.
    @MainActor
    func testALookSweepsLeftoversOlderThanAnyAttempt() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        let files = FileManager.default
        let old = layout.incoming.appendingPathComponent("crashed")
        let young = layout.incoming.appendingPathComponent("running")
        let aside = layout.directory.appendingPathComponent("previous-aside-x.app")
        for folder in [old, young, aside] { try files.createDirectory(at: folder, withIntermediateDirectories: true) }
        let past = Date().addingTimeInterval(-UpdateStager.leftoverAge - 60)
        for folder in [old, aside] { try files.setAttributes([.modificationDate: past], ofItemAtPath: folder.path) }
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        XCTAssertFalse(files.fileExists(atPath: old.path))
        XCTAssertFalse(files.fileExists(atPath: aside.path))
        XCTAssertTrue(files.fileExists(atPath: young.path))
    }

    /// Transfers ask for `Accept-Encoding: identity`, so the bytes counted against the feed's
    /// `length` are the bytes on the wire that were signed. Measured against a loopback server
    /// that records the request it was sent.
    func testTransfersAskForAnUncompressedBody() async throws {
        let script = root.appendingPathComponent("record.py")
        let recorded = root.appendingPathComponent("request.txt")
        try Data("""
        import socket, sys
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        print("port %d" % server.getsockname()[1], flush=True)
        connection, _ = server.accept()
        request = connection.recv(65536)
        open(sys.argv[1], "wb").write(request)
        connection.sendall(b"HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\nConnection: close\\r\\n\\r\\nok")
        connection.close()

        """.utf8).write(to: script)
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-I", script.path, recorded.path]
        let output = Pipe()
        server.standardOutput = output
        server.standardError = FileHandle.nullDevice
        try server.run()
        defer { server.terminate() }
        let port = try XCTUnwrap(Self.servedPort(output.fileHandleForReading))
        let body = try await URLSessionTransport().fetch(
            URL(string: "http://127.0.0.1:\(port)/index.xml")!, maximumBytes: 1_024
        )
        XCTAssertEqual(body, Data("ok".utf8))
        let request = String(decoding: try Data(contentsOf: recorded), as: UTF8.self).lowercased()
        XCTAssertTrue(request.contains("accept-encoding: identity\r\n"), request)
    }

    /// T60: the update session neither stores nor sends a cookie. A loopback feed sets one with a
    /// redirect, which the same session follows, and sets another with its answer. Without the
    /// fix the redirected request carries `Cookie: session=abc`. Each transfer has a session of
    /// its own, so the second look starts with no cookie either way.
    func testTheUpdateSessionSendsNoCookieBack() async throws {
        let recorded = root.appendingPathComponent("cookies.txt")
        let script = """
            import http.server, sys
            class Handler(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.0"
                def do_GET(self):
                    with open(sys.argv[1], "a") as record:
                        record.write("%s cookie=%s\\n" % (self.path, self.headers.get("Cookie")))
                    if self.path == "/index.xml":
                        self.send_response(302)
                        self.send_header("Set-Cookie", "session=abc; Path=/")
                        self.send_header("Location", "/moved.xml")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Set-Cookie", "later=def; Path=/")
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"ok")
                def log_message(self, *args):
                    pass
            server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
            print("port", server.server_address[1], flush=True)
            server.serve_forever()
            """
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-I", "-B", "-c", script, recorded.path]
        let output = Pipe()
        server.standardOutput = output
        server.standardError = FileHandle.nullDevice
        try server.run()
        defer { server.terminate() }
        let port = try XCTUnwrap(Self.servedPort(output.fileHandleForReading))
        let transport = URLSessionTransport()
        for _ in 0..<2 {
            let body = try await transport.fetch(
                URL(string: "http://127.0.0.1:\(port)/index.xml")!, maximumBytes: 1_024
            )
            XCTAssertEqual(body, Data("ok".utf8))
        }
        let lines = String(decoding: try Data(contentsOf: recorded), as: UTF8.self)
            .split(separator: "\n").map(String.init)
        XCTAssertEqual(lines, [
            "/index.xml cookie=None", "/moved.xml cookie=None",
            "/index.xml cookie=None", "/moved.xml cookie=None",
        ])
        let configuration = CappedTransfer.configuration()
        XCTAssertNil(configuration.httpCookieStorage)
        XCTAssertFalse(configuration.httpShouldSetCookies)
        XCTAssertEqual(configuration.httpCookieAcceptPolicy, .never)
    }

    // MARK: - Round 5

    /// `launchctl print` output for an SMAppService menubar job, laid out from the lines the
    /// round-4 review measured read-only on the live job: no `program = ` line, a relative
    /// `program identifier`, `arguments` holding the bare name, and the running process's pid.
    static let measuredMenubarPrint = """
        gui/501/com.github.arubdesu.downtimer.app = {
        \tactive count = 1
        \tpath = (submitted by smd.412)
        \ttype = LaunchAgent
        \tstate = running

        \tprogram identifier = Contents/MacOS/Downtimer (mode: 2)
        \targuments = {
        \t\tDowntimer
        \t}

        \tpid = 4242
        \timmediate reason = speculative
        }
        """

    /// Item 1: the menubar job's executable is the one its running process has, read by pid
    /// before the swap; `program identifier` and `arguments` never name a path for an
    /// SMAppService job. The restart reads it before installing and hands it to the relaunch.
    @MainActor
    func testTheMenubarJobsExecutableIsReadFromItsPidBeforeTheSwap() async throws {
        XCTAssertEqual(UpdateOffer.launchdPid(fromPrint: Self.measuredMenubarPrint), 4242)
        XCTAssertNil(UpdateOffer.launchdPid(fromPrint: "Bad request.\nCould not find service"))
        let own = try XCTUnwrap(UpdateOffer.executable(ofPid: getpid()))
        XCTAssertTrue(FileManager.default.isExecutableFile(atPath: own), own)
        let installed = URL(fileURLWithPath: "/Applications/Downtimer.app")
        XCTAssertEqual(
            UpdateOffer.relaunchPlan(
                serviceName: nil, launchdExecutable: "/Applications/Downtimer.app/Contents/MacOS/Downtimer",
                installed: installed
            ), .kickstartLaunchdCopy
        )
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let executable = harness.layout.installedApp.appendingPathComponent("Contents/MacOS/Downtimer").path
        harness.launchdExecutable = executable
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        harness.offer.restart()
        XCTAssertEqual(harness.relaunchedExecutables, [executable])
    }

    /// Item 2, refuted: a copy opened by hand that is the new build, beside launchd's copy, waits
    /// while its own check is in flight, because `reportHealthIfPending` runs before the hand-off
    /// is decided and `InUse.updateCheck` keeps it.
    @MainActor
    func testAHandOpenedNewBuildWaitsWhileItsCheckIsInFlight() throws {
        let harness = try OfferHarness(test: self, preferences: [:])
        try FileManager.default.createDirectory(at: harness.layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(
            layout: harness.layout, fromBuild: "20261101.0000", toBuild: "20261201.0000", now: Date()
        ) { _ in nil })
        XCTAssertTrue(harness.offer.healthCheckInFlight)
        let decision = AgentRegistration.handOff(
            runningAs: nil, menubarStatus: .enabled,
            copies: [AgentRegistration.RunningCopy(pid: 41, serviceName: AgentRegistration.menubarLabel,
                                                   policy: .accessory)],
            ownPid: 7, inUse: AgentRegistration.InUse(updateCheck: harness.offer.healthCheckInFlight),
            waitedOut: true
        )
        guard case .wait = decision else { return XCTFail("\(decision)") }
    }

    /// Item 3: under the swap locks the staged build must be newer than the one installed, and
    /// the check is armed from the installed build on disk, not the running process's own.
    @MainActor
    func testAnInstallNeverDowngradesAndArmsFromTheBuildOnDisk() async throws {
        let layout = try stagedLayout(installed: "3", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.install(signing: acceptAll, arm: { _, _ in nil }),
                       .failed("build 2 is not newer than the installed build 3"))
        XCTAssertEqual(build(at: layout.installedApp), "3")
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], writesPending: true)
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        // Another copy installed a newer build than this process runs.
        try FileManager.default.removeItem(at: harness.layout.installedApp)
        try makeBundle(harness.layout.installedApp, build: "20261205.0000")
        harness.offer.restart()
        XCTAssertEqual(harness.armed, ["20261205.0000 -> 20261212.1200"])
        XCTAssertEqual(UpdateHealth.pending(in: harness.layout)?.fromBuild, "20261205.0000")
    }

    /// Item 4: two copies in one folder keep separate update state, so neither finishes,
    /// stages over or deletes the other's. `Downtimer.app` keeps the folder name it always had.
    /// A journal for another installed path is left alone.
    func testCopiesInOneFolderKeepSeparateUpdateState() throws {
        let folder = root.appendingPathComponent("Applications")
        let main = UpdateLayout(installedApp: folder.appendingPathComponent("Downtimer.app"))
        let sibling = UpdateLayout(installedApp: folder.appendingPathComponent("Downtimer copy.app"))
        XCTAssertEqual(main.directory.lastPathComponent, ".Downtimer-update.noindex")
        XCTAssertNotEqual(main.directory, sibling.directory)
        XCTAssertEqual(sibling.legacyDirectory, main.directory)
        try makeBundle(sibling.installedApp, build: "1")
        try FileManager.default.createDirectory(at: sibling.directory, withIntermediateDirectories: true)
        var intent = InstallIntent(fromBuild: "1", toBuild: "2", startedUTC: "t")
        intent.installedApp = main.installedApp.path
        try JSONEncoder().encode(intent).write(to: sibling.installIntent)
        let installer = UpdateInstaller(layout: sibling, lockDirectory: lockDirectory)
        XCTAssertNil(installer.recover(arm: { _, _ in XCTFail("not this copy's"); return nil }))
        XCTAssertNotNil(installer.interruptedInstall(), "another path's journal is left alone")
    }

    /// Item 4: the first update of a renamed copy is armed by the build before this one, in the
    /// shared folder, and judged there by its watcher; the new build reports there.
    @MainActor
    func testARenamedCopyReportsToTheFirstUpdatesWatcherInTheSharedFolder() throws {
        let app = root.appendingPathComponent("Applications/Downtimer 2.app")
        try makeBundle(app, build: "20261201.0000")
        let layout = UpdateLayout(installedApp: app)
        let shared = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
        try FileManager.default.createDirectory(at: shared.directory, withIntermediateDirectories: true)
        let pending = PendingHealth(fromBuild: "20261101.0000", toBuild: "20261201.0000",
                                    armedUTC: ISO8601DateFormatter().string(from: Date()), installedApp: app.path)
        try JSONEncoder().encode(pending).write(to: shared.pendingHealth)
        let offer = UpdateOffer(environment: UpdateOffer.Environment(
            defaults: FakePreferences([:], forced: []), installedApp: app, runningBuild: "20261201.0000",
            publicKey: Self.rfcPublic, lockDirectory: lockDirectory,
            system: ProcessInfo.processInfo.operatingSystemVersion, signing: acceptAll,
            transport: FakeTransport(feed: Data(), archive: Data()), unpack: { _, _ in }, isBusy: { false },
            arm: { _, _, _ in nil }, relaunch: { _, _ in nil }, log: { _ in }, userName: "u", userID: 501,
            owner: { _ in 501 }, management: { .unmanaged }, elevate: { _ in .declined }
        ))
        offer.reportHealthIfPending()
        XCTAssertEqual(UpdateHealth.report(in: shared)?.build, "20261201.0000")
        XCTAssertNil(UpdateHealth.report(in: layout))
    }

    /// Item 5: a timeout strike is kept with the attempt it belongs to, in one write, so the
    /// same attempt run again after a crash between the strike and the mark counts once.
    func testAnInterruptedTimeoutCountsOncePerAttempt() throws {
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date()) { _ in nil })
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let applications = layout.installedApp.deletingLastPathComponent()
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: applications.path)
        _ = installer.rollBack(cause: .timedOut, attempt: attempt)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: applications.path)
        // The crash: the mark on the pending record was not written.
        try JSONEncoder().encode(attempt).write(to: layout.pendingHealth)
        guard case .swapped = installer.rollBack(cause: .timedOut, attempt: attempt) else {
            return XCTFail("no rollback")
        }
        XCTAssertEqual(installer.timedOutBuilds(), ["2"])
        XCTAssertEqual(installer.refusedBuilds(), [], "one attempt is one strike")
    }

    /// Item 6: a watcher whose attempt was superseded, armed again with a new time, swaps
    /// nothing and records nothing; nor does one whose `previous/` holds another build.
    func testASupersededWatcherDoesNotRollBackTheCurrentAttempt() throws {
        let layout = try installedLayout()
        let first = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: first) { _ in nil })
        let old = try XCTUnwrap(UpdateHealth.pending(in: layout))
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2",
                                      now: first.addingTimeInterval(600)) { _ in nil })
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        guard case .failed = installer.rollBack(cause: .failed, attempt: old) else {
            return XCTFail("a superseded attempt rolled back")
        }
        XCTAssertEqual(build(at: layout.installedApp), "2")
        XCTAssertEqual(installer.refusedBuilds(), [])
        let current = try XCTUnwrap(UpdateHealth.pending(in: layout))
        try FileManager.default.removeItem(at: layout.previousApp)
        try makeBundle(layout.previousApp, build: "0")
        guard case .failed = installer.rollBack(cause: .failed, attempt: current) else {
            return XCTFail("rolled back to a build the attempt did not come from")
        }
        XCTAssertEqual(build(at: layout.installedApp), "2")
    }

    /// Item 7: within one boot, "in flight" counts awake time like the judgment does, so a Mac
    /// that slept does not reopen updates while the watcher still waits; across a restart, or
    /// for a record without the fields, the wall clock decides.
    func testInFlightCountsAwakeTimeWithinOneBoot() throws {
        let layout = try installedLayout()
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed) { _ in nil })
        var pending = try XCTUnwrap(UpdateHealth.pending(in: layout))
        pending.armedUptime = 1_000
        pending.bootSession = "boot-a"
        try JSONEncoder().encode(pending).write(to: layout.pendingHealth)
        let later = armed.addingTimeInterval(UpdateHealth.watcherLifetime + 3_600)
        XCTAssertNotNil(UpdateHealth.anyInFlight(layout: layout, now: later, uptime: 1_100, bootSession: "boot-a"))
        XCTAssertNil(UpdateHealth.anyInFlight(layout: layout, now: later, uptime: 1_100, bootSession: "boot-b"))
        XCTAssertNil(UpdateHealth.anyInFlight(layout: layout, now: later))
        XCTAssertNil(UpdateHealth.anyInFlight(
            layout: layout, now: later, uptime: 1_000 + UpdateHealth.watcherLifetime + 1, bootSession: "boot-a"
        ))
    }

    /// Item 7: the watcher's wait for the locks is measured in awake time too.
    func testAWatcherWaitsForTheLocksInAwakeTime() throws {
        let layout = try installedLayout()
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed) { _ in nil })
        UpdateHealth.write(HealthReport(build: "2", menubarUTC: ISO8601DateFormatter().string(from: armed),
                                        daemonImports: false, checksDryRun: true, failures: ["x"]), in: layout)
        var held: Int32? = try holdLock("apple")
        var clock = armed.addingTimeInterval(5)
        var awake: TimeInterval = 100
        var sleeps = 0
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { clock },
            sleep: { seconds in
                sleeps += 1
                // The Mac slept for an hour during this wait, and was awake for `seconds`.
                clock = clock.addingTimeInterval(3_600)
                awake += seconds
                if sleeps == 3, let handle = held { close(handle); held = nil }
            },
            stopFailedCopies: {}, relaunch: { _ in }, lockWait: 60, uptime: { awake }
        )
        if let handle = held { close(handle) }
        guard case .rolledBack = outcome else { return XCTFail("\(outcome)") }
    }

    /// Item 7: a relaunch resumes unfinished probes by awake time within one boot, so an hour
    /// asleep since the menubar came up does not leave them abandoned.
    @MainActor
    func testARelaunchResumesProbesByAwakeTime() async throws {
        let harness = try OfferHarness(test: self, preferences: [:])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(
            layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000", now: Date()
        ) { _ in nil })
        var report = HealthReport(build: "20261201.0000",
                                  menubarUTC: ISO8601DateFormatter().string(from: Date().addingTimeInterval(-3_600)),
                                  daemonImports: nil, checksDryRun: nil, failures: [])
        report.menubarUptime = ProcessInfo.processInfo.systemUptime - 5
        report.bootSession = UpdateHealth.currentBootSession()
        XCTAssertNotNil(report.bootSession)
        UpdateHealth.write(report, in: layout)
        harness.offer.reportHealthIfPending()
        let deadline = Date().addingTimeInterval(5)
        while UpdateHealth.report(in: layout)?.isFinal != true, Date() < deadline {
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        XCTAssertEqual(UpdateHealth.report(in: layout)?.isFinal, true)
    }

    /// Item 8: each installed path has its own watcher label, so copies in different folders do
    /// not boot out each other's watcher. The label the first update's older watcher was started
    /// under, the only one that build knows, still counts as a watcher, so none is started
    /// beside it.
    func testEachInstalledPathHasItsOwnWatcherLabelAndTheOldOneStillCounts() throws {
        let one = UpdateLayout(installedApp: URL(fileURLWithPath: "/Applications/Downtimer.app"))
        let two = UpdateLayout(installedApp: URL(fileURLWithPath: "/Users/me/Applications/Downtimer.app"))
        XCTAssertNotEqual(UpdateHealth.rollbackLabel(for: one), UpdateHealth.rollbackLabel(for: two))
        XCTAssertTrue(UpdateHealth.rollbackLabel(for: one).hasPrefix(UpdateHealth.rollbackLabel + "."))
        XCTAssertEqual(UpdateHealth.watcherLabels(for: one),
                       [UpdateHealth.rollbackLabel(for: one), UpdateHealth.rollbackLabel])
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date()) { _ in nil })
        let agent = try XCTUnwrap(NSDictionary(contentsOf: layout.rollbackAgent))
        XCTAssertEqual(agent["Label"] as? String, UpdateHealth.rollbackLabel(for: layout))
        var commands: [[String]] = []
        _ = UpdateHealth.bootstrapAgent(layout.rollbackAgent, label: UpdateHealth.rollbackLabel(for: layout)) {
            commands.append([$0] + $1)
            return 0
        }
        XCTAssertFalse(commands.joined().contains { $0.hasSuffix("/" + UpdateHealth.rollbackLabel) },
                       "the old label's job is never booted out: \(commands)")
    }

    /// Item 9: a relaunch that started nothing puts the install back, with no verdict: the
    /// build never ran, so neither a failure nor a timeout is charged to it.
    @MainActor
    func testARelaunchThatStartsNothingPutsTheInstallBackWithoutAVerdict() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], writesPending: true)
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        harness.relaunchFailure = "launchctl kickstart exited 113; open -n exited 1"
        harness.offer.restart()
        let layout = harness.layout
        XCTAssertEqual(build(at: layout.installedApp), "20261201.0000")
        XCTAssertEqual(build(at: layout.stagedApp), "20261212.1200")
        XCTAssertNil(UpdateHealth.pending(in: layout))
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.refusedBuilds(), [])
        XCTAssertEqual(installer.timedOutBuilds(), [])
        XCTAssertTrue(harness.offer.isStaged, "offered again")
    }

    /// Item 10: the journal and the folder holding it are flushed before the exchange, and the
    /// results before the journal is cleared.
    func testTheJournalIsMadeDurableAroundTheSwap() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var flushed: [(path: String, installed: String?, journal: Bool)] = []
        installer.flush = { url in
            flushed.append((url.path, self.build(at: layout.installedApp),
                            FileManager.default.fileExists(atPath: layout.installIntent.path)))
            return nil
        }
        guard case .swapped = installer.install(signing: acceptAll, arm: { _, _ in nil }) else {
            return XCTFail("no install")
        }
        let beforeSwap = flushed.filter { $0.installed == "1" }.map(\.path)
        XCTAssertTrue(beforeSwap.contains(layout.installIntent.path), "\(flushed)")
        XCTAssertTrue(beforeSwap.contains(layout.directory.path), "\(flushed)")
        let afterSwap = flushed.filter { $0.installed == "2" && $0.journal }.map(\.path)
        XCTAssertTrue(afterSwap.contains(layout.installedApp.deletingLastPathComponent().path), "\(flushed)")
        XCTAssertTrue(afterSwap.contains(layout.directory.path), "\(flushed)")
    }

    /// Item 11: when the newest selectable build is below this feed's floor, the look says so
    /// and downloads nothing, rather than downloading it every day to refuse it.
    @MainActor
    func testASelectionBelowTheFloorExplainsItWithoutDownloading() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        try JSONEncoder().encode([
            "https://updates.example.com/index.xml": FeedFloor(build: "20261231.0000", seenUTC: "t"),
        ]).write(to: layout.feedFloor)
        try JSONEncoder().encode(["20261231.0000"]).write(to: layout.refusedRecord)
        let feed = String(decoding: harness.transport.feed, as: UTF8.self)
        harness.transport.feed = Data(feed.replacingOccurrences(
            of: "<item>", with: "<item><title>x</title><sparkle:version>20261231.0000</sparkle:version>"
                + "<enclosure url=\"https://updates.example.com/n.zip\" length=\"1\" sparkle:edSignature=\"c2ln\"/></item><item>"
        ).utf8)
        await harness.offer.check()
        XCTAssertEqual(harness.transport.downloads, 0)
        XCTAssertTrue(harness.offer.note.contains("below build 20261231.0000"), harness.offer.note)
    }

    /// Low: an expired pending record from an earlier attempt is cleared before an install
    /// arms, so a recovery cannot take it for this attempt's.
    func testAnInstallClearsAnExpiredPendingRecordBeforeArming() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2",
                                      now: Date().addingTimeInterval(-86_400), uptime: nil) { _ in nil })
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var pendingWhileArming: PendingHealth?
        guard case .swapped = installer.install(signing: acceptAll, arm: { _, _ in
            pendingWhileArming = UpdateHealth.pending(in: layout)
            return nil
        }) else { return XCTFail("no install") }
        XCTAssertNil(pendingWhileArming)
    }

    /// Low: a verdict that could not be written keeps the pending record, which holds updates
    /// off at any age, until a look writes the verdict and finishes the rollback.
    @MainActor
    func testAnUnwritableVerdictHoldsUpdatesUntilALookWritesIt() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        try makeBundle(layout.previousApp, build: "20261101.0000")
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000",
                                      now: Date().addingTimeInterval(-86_400), uptime: nil) { _ in nil })
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        XCTAssertNil(UpdateHealth.anyInFlight(layout: layout, now: Date()), "a day old, out of flight unmarked")
        try FileManager.default.createDirectory(at: layout.refusedRecord, withIntermediateDirectories: true)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        guard case .swapped = installer.rollBack(cause: .failed, attempt: attempt) else { return XCTFail("no rollback") }
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.unrecordedVerdict, "failed")
        XCTAssertNotNil(UpdateHealth.anyInFlight(layout: layout, now: Date()), "held at any age")
        try FileManager.default.removeItem(at: layout.refusedRecord)
        await harness.offer.check()
        XCTAssertEqual(installer.refusedBuilds(), ["20261201.0000"])
        XCTAssertNil(UpdateHealth.pending(in: layout))
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.previousApp.path))
    }

    /// Low: a `previous-aside-` bundle is aged by the time in its name, since a rename keeps the
    /// bundle's own old modification time.
    @MainActor
    func testAsideBundlesAreAgedByTheTimeInTheirName() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        let layout = harness.layout
        let files = FileManager.default
        let now = Int(Date().timeIntervalSince1970)
        let fresh = layout.directory.appendingPathComponent("previous-aside-\(now)-\(UUID().uuidString).app")
        let stale = layout.directory.appendingPathComponent(
            "previous-aside-\(now - Int(UpdateStager.leftoverAge) - 60)-\(UUID().uuidString).app")
        // Not a time: an exponent, and a name from before the time was in it whose UUID starts
        // with digits. Both are aged by their modification time, a moment ago.
        let exponent = layout.directory.appendingPathComponent("previous-aside-1e3-\(UUID().uuidString).app")
        let oldName = layout.directory.appendingPathComponent("previous-aside-20261225-aaaa-bbbb-cccc-dddddddddddd.app")
        for folder in [fresh, stale, exponent, oldName] {
            try files.createDirectory(at: folder, withIntermediateDirectories: true)
        }
        let past = Date().addingTimeInterval(-UpdateStager.leftoverAge - 600)
        try files.setAttributes([.modificationDate: past], ofItemAtPath: fresh.path)
        await harness.offer.check()
        XCTAssertTrue(files.fileExists(atPath: fresh.path), "renamed a moment ago")
        XCTAssertTrue(files.fileExists(atPath: exponent.path), "an exponent is not a time")
        XCTAssertTrue(files.fileExists(atPath: oldName.path), "a UUID's first group is not a time")
        XCTAssertFalse(files.fileExists(atPath: stale.path))
    }

    // MARK: - Integration: python3 -m http.server on loopback

    /// The real URLSession transport and `ditto`, against a feed and archive served by the
    /// `http.server` that ships with macOS, bound to 127.0.0.1 on a port the kernel picks.
    func testStagingFromAFeedServedOnLoopback() async throws {
        let served = root.appendingPathComponent("served")
        try FileManager.default.createDirectory(at: served, withIntermediateDirectories: true)
        let source = try makeBundle(root.appendingPathComponent("source/Downtimer.app"), build: "20261212.1200")
        let archive = served.appendingPathComponent("Downtimer.zip")
        XCTAssertEqual(Self.run("/usr/bin/ditto", ["-c", "-k", "--keepParent", source.path, archive.path]), 0)
        let bytes = try Data(contentsOf: archive)
        let key = try Curve25519.Signing.PrivateKey(rawRepresentation: Self.rfcSeed)
        let signature = try key.signature(for: bytes).base64EncodedString()

        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-u", "-m", "http.server", "0", "--bind", "127.0.0.1", "--directory", served.path]
        let output = Pipe()
        server.standardOutput = output
        server.standardError = FileHandle.nullDevice
        try server.run()
        defer { server.terminate() }
        let port = try XCTUnwrap(Self.servedPort(output.fileHandleForReading))
        let base = "http://127.0.0.1:\(port)"
        let feed = Self.feed(items: [Self.item(
            build: "20261212.1200", url: "\(base)/Downtimer.zip", length: bytes.count, signature: signature
        )])
        try Data(feed.utf8).write(to: served.appendingPathComponent("index.xml"))

        let layout = try installedLayout(previous: false, installedBuild: "20261201.0000")
        let stager = UpdateStager(
            layout: layout, lockDirectory: lockDirectory, publicKey: Self.rfcPublic,
            runningBuild: "20261201.0000", system: ProcessInfo.processInfo.operatingSystemVersion,
            signing: acceptAll, transport: URLSessionTransport(), unpack: UpdateStager.dittoUnpack
        )
        let outcome = await stager.stage(feedURL: URL(string: "\(base)/index.xml")!)
        guard case .staged(let record) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(record.build, "20261212.1200")
        XCTAssertEqual(build(at: layout.stagedApp), "20261212.1200")
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.incoming.path))

        // The same server, a signature from another key: refused, and nothing new is staged.
        try FileManager.default.removeItem(at: layout.directory)
        let forged = try Curve25519.Signing.PrivateKey().signature(for: bytes).base64EncodedString()
        let forgedFeed = Self.feed(items: [Self.item(
            build: "20261212.1200", url: "\(base)/Downtimer.zip", length: bytes.count, signature: forged
        )])
        try Data(forgedFeed.utf8).write(to: served.appendingPathComponent("index.xml"))
        let refused = await stager.stage(feedURL: URL(string: "\(base)/index.xml")!)
        XCTAssertEqual(
            refused, .refused("build 20261212.1200: the archive's Ed25519 signature does not verify")
        )
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.stagedApp.path))
    }

    /// The real transport stops a body past its limit while it arrives, with or without a
    /// `Content-Length`, so a host sending more than the feed names cannot fill the disk.
    func testTheTransportStopsABodyPastItsLimitWhileItArrives() async throws {
        let script = """
            import http.server, sys
            class Handler(http.server.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.0"
                def do_GET(self):
                    self.send_response(200)
                    if self.path == "/sized":
                        self.send_header("Content-Length", str(4 * 1048576))
                    self.end_headers()
                    try:
                        for _ in range(64):
                            self.wfile.write(b"x" * 65536)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                def log_message(self, *args):
                    pass
            server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
            print("port", server.server_address[1], flush=True)
            server.serve_forever()
            """
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-I", "-B", "-c", script]
        let output = Pipe()
        server.standardOutput = output
        server.standardError = FileHandle.nullDevice
        try server.run()
        defer { server.terminate() }
        let port = try XCTUnwrap(Self.servedPort(output.fileHandleForReading))
        let transport = URLSessionTransport()
        for path in ["unsized", "sized"] {
            let destination = root.appendingPathComponent("\(path).zip")
            do {
                try await transport.download(
                    URL(string: "http://127.0.0.1:\(port)/\(path)")!, to: destination, maximumBytes: 100_000
                )
                XCTFail("\(path): a body past the limit was accepted")
            } catch {
                let size = (try? FileManager.default.attributesOfItem(atPath: destination.path)[.size] as? Int) ?? 0
                XCTAssertLessThanOrEqual(size, 100_000, "\(path): \(error)")
            }
        }
        do {
            _ = try await transport.fetch(URL(string: "http://127.0.0.1:\(port)/unsized")!, maximumBytes: 1000)
            XCTFail("a feed past the limit was accepted")
        } catch {
            XCTAssertTrue("\(error)".contains("sent more than 1000 bytes"), "\(error)")
        }
    }

    /// A release-sized archive, about 12 MB, through the real transport from a loopback server,
    /// timed. Reading the body a byte at a time took 87.9s for this size, nearly all of it
    /// system time; the bound is far above a chunked read and far below that.
    func testAReleaseSizedArchiveDownloadsInSeconds() async throws {
        let served = root.appendingPathComponent("served-large")
        try FileManager.default.createDirectory(at: served, withIntermediateDirectories: true)
        let size = 12 * 1_048_576
        try Data(repeating: 0x5A, count: size).write(to: served.appendingPathComponent("a.zip"))
        let server = Process()
        server.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        server.arguments = ["-u", "-m", "http.server", "0", "--bind", "127.0.0.1", "--directory", served.path]
        let output = Pipe()
        server.standardOutput = output
        server.standardError = FileHandle.nullDevice
        try server.run()
        defer { server.terminate() }
        let port = try XCTUnwrap(Self.servedPort(output.fileHandleForReading))
        let destination = root.appendingPathComponent("large.zip")
        let started = Date()
        try await URLSessionTransport().download(
            URL(string: "http://127.0.0.1:\(port)/a.zip")!, to: destination, maximumBytes: size
        )
        let seconds = Date().timeIntervalSince(started)
        print("Downtimer: 12 MiB download through URLSessionTransport took \(seconds)s")
        XCTAssertEqual(try FileManager.default.attributesOfItem(atPath: destination.path)[.size] as? Int, size)
        XCTAssertLessThan(seconds, 10)
    }

    // MARK: - Round 5 review

    /// Item 1: an undo whose reverse exchange fails keeps the attempt and its watcher's plist,
    /// so the watcher still judges the build that is installed, and leaves no journal.
    func testAnUndoWhoseExchangeFailsKeepsTheAttempt() throws {
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date(), uptime: nil) { _ in nil })
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let applications = layout.installedApp.deletingLastPathComponent()
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: applications.path)
        let failure = installer.undoAfterFailedRelaunch(attempt: attempt)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: applications.path)
        XCTAssertNotNil(failure)
        XCTAssertEqual(build(at: layout.installedApp), "2")
        XCTAssertTrue(attempt.isAttempt(UpdateHealth.pending(in: layout)), "the attempt stays for its watcher")
        XCTAssertTrue(FileManager.default.fileExists(atPath: layout.rollbackAgent.path))
        XCTAssertNil(installer.interruptedInstall())
    }

    /// Item 1: a restage that fails after the reverse exchange keeps the undo's journal, and the
    /// next recovery finishes it: the new build staged with its record, no attempt, no verdict.
    func testAnUndoWhoseRestageFailsIsFinishedByTheNextRecovery() throws {
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date(), uptime: nil) { _ in nil })
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let stagedFolder = layout.stagedApp.deletingLastPathComponent()
        try? FileManager.default.removeItem(at: stagedFolder)
        try Data().write(to: stagedFolder)
        XCTAssertNotNil(installer.undoAfterFailedRelaunch(attempt: attempt))
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertNotNil(installer.interruptedInstall(), "the undo's journal stays")
        try FileManager.default.removeItem(at: stagedFolder)
        XCTAssertNotNil(installer.recover(arm: { _, _ in XCTFail("an undo arms nothing"); return nil }))
        XCTAssertNil(installer.interruptedInstall())
        XCTAssertEqual(build(at: layout.stagedApp), "2")
        XCTAssertEqual(installer.stagedRecord()?.build, "2")
        XCTAssertNil(UpdateHealth.pending(in: layout))
        XCTAssertEqual(installer.refusedBuilds(), [])
        XCTAssertEqual(installer.timedOutBuilds(), [])
    }

    /// Item 1: a recovery's relaunch that starts nothing is put back by the same undo, rather
    /// than left for the watcher to time out a build that never ran.
    @MainActor
    func testARecoveryRelaunchThatStartsNothingPutsTheInstallBack() throws {
        let harness = try OfferHarness(test: self, preferences: [:], writesPending: true)
        let layout = harness.layout
        try interruptAfterTheSwap(layout)
        harness.relaunchFailure = "open -n exited 1"
        harness.offer.recoverInterruptedInstall()
        XCTAssertEqual(harness.relaunched, [layout.installedApp])
        XCTAssertEqual(build(at: layout.installedApp), "20261201.0000")
        XCTAssertEqual(build(at: layout.stagedApp), "20261212.1200")
        XCTAssertNil(UpdateHealth.pending(in: layout))
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.refusedBuilds(), [])
        XCTAssertEqual(installer.timedOutBuilds(), [])
    }

    /// Item 2: a journal that could not be made durable stops the install before the swap.
    func testAJournalThatIsNotDurableStopsTheInstallBeforeTheSwap() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        installer.flush = { url in url.path == layout.installIntent.path ? "fixture: the drive refused" : nil }
        guard case .failed(let why) = installer.install(signing: acceptAll, arm: { _, _ in
            XCTFail("armed")
            return nil
        }) else { return XCTFail("installed") }
        XCTAssertTrue(why.contains("fixture: the drive refused"), why)
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertNil(installer.interruptedInstall())
    }

    /// Item 2: one commit step, for the install and for a recovery, flushes the armed records and
    /// the folders before the journal goes, and keeps the journal when a flush fails.
    func testTheCommitFlushesTheArmedRecordsAndKeepsTheJournalOnFailure() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var flushed: [String] = []
        var failing: String? = layout.directory.path
        installer.flush = { url in
            guard FileManager.default.fileExists(atPath: layout.installIntent.path) else { return nil }
            flushed.append(url.path)
            return self.build(at: layout.installedApp) == "2" && url.path == failing ? "fixture: refused" : nil
        }
        let arm: (String, String) -> String? = { from, to in
            UpdateHealth.arm(layout: layout, fromBuild: from, toBuild: to, now: Date(), uptime: nil) { _ in nil }
        }
        guard case .swapped(let note) = installer.install(signing: acceptAll, arm: arm) else {
            return XCTFail("no install")
        }
        XCTAssertNotNil(installer.interruptedInstall(), "kept while what it records is not durable")
        XCTAssertTrue(note?.contains("fixture: refused") == true, "\(String(describing: note))")
        XCTAssertTrue(flushed.contains(layout.pendingHealth.path), "\(flushed)")
        XCTAssertTrue(flushed.contains(layout.rollbackAgent.path), "\(flushed)")
        failing = nil
        flushed = []
        XCTAssertNotNil(installer.recover(arm: { _, _ in XCTFail("armed again"); return nil }, ensureWatcher: { nil }))
        XCTAssertNil(installer.interruptedInstall())
        XCTAssertTrue(flushed.contains(layout.pendingHealth.path), "\(flushed)")
        XCTAssertTrue(flushed.contains(layout.directory.path), "\(flushed)")
    }

    /// Item 3: a look records what the feed lists under the lock, even with nothing staged, and a
    /// download that finishes after a later look found its build gone stages nothing.
    @MainActor
    func testADownloadThatFinishesAfterTheFeedDroppedItsBuildStagesNothing() async throws {
        let feedURL = URL(string: "https://updates.example.com/index.xml")!
        let harness = try OfferHarness(test: self, preferences: [UpdatePreferences.feedURLKey: feedURL.absoluteString])
        let installer = UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
        let listed = harness.transport.feed
        harness.transport.feed = Data(UpdaterTests.feed(items: []).utf8)
        await harness.offer.check()
        XCTAssertEqual(installer.feedListings()[feedURL.absoluteString]?.builds, [])
        harness.transport.feed = listed
        harness.transport.duringDownload = {
            // A later look, by another process, read the feed without the build.
            XCTAssertTrue(installer.writeListing([], feedURL: feedURL, fetched: Date().addingTimeInterval(1)))
        }
        await harness.offer.check()
        XCTAssertFalse(harness.offer.isStaged, harness.offer.note)
        XCTAssertNil(installer.stagedRecord())
    }

    /// Item 4: `withdrawn.json` is written only under `update.lock`: a held lock leaves it as it
    /// was, the subtraction of a build listed again included.
    @MainActor
    func testTheWithdrawnRecordIsWrittenOnlyUnderTheLock() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        let installer = UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
        installer.writeWithdrawn(["20261101.0000"])
        harness.transport.feed = Data(UpdaterTests.feed(items: [UpdaterTests.item(build: "20261101.0000")]).utf8)
        let handle = open(harness.layout.directoryLock.path, O_CREAT | O_RDWR, 0o644)
        XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0)
        await harness.offer.check()
        close(handle)
        XCTAssertEqual(installer.withdrawnBuilds(), ["20261101.0000"])
    }

    /// Item 5: a healthy watcher removes the attempt's records only under `update.lock`, and
    /// waits for it.
    func testAHealthyWatcherClearsItsRecordsUnderTheLock() throws {
        let layout = try installedLayout()
        let armed = Date()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed, uptime: nil) { _ in nil })
        UpdateHealth.write(HealthReport(build: "2", menubarUTC: ISO8601DateFormatter().string(from: armed),
                                        daemonImports: true, checksDryRun: true, failures: []), in: layout)
        var held: Int32? = open(layout.directoryLock.path, O_CREAT | O_RDWR, 0o644)
        XCTAssertEqual(flock(held ?? -1, LOCK_EX | LOCK_NB), 0)
        var pendingWhileHeld = false
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { armed.addingTimeInterval(5) },
            sleep: { _ in
                if let handle = held {
                    pendingWhileHeld = UpdateHealth.pending(in: layout) != nil
                    close(handle)
                    held = nil
                }
            },
            stopFailedCopies: {}, relaunch: { _ in }, uptime: { nil }
        )
        if let handle = held { close(handle) }
        XCTAssertEqual(outcome, .healthy)
        XCTAssertTrue(pendingWhileHeld, "nothing is removed while the lock is held")
        XCTAssertNil(UpdateHealth.pending(in: layout))
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.rollbackAgent.path))
    }

    /// Item 6: an import stopped at its limit still runs the dry run, and a definite false from
    /// it is a failure.
    func testAStoppedImportStillRunsTheDryRunAndItsFalseWins() {
        var ran: [String] = []
        let result = UpdateHealth.probe(app: URL(fileURLWithPath: "/tmp/Fixture/Downtimer.app"), python: "/p") {
            executable, _ in
            ran.append(executable)
            return executable == "/p" ? UpdateHealth.stoppedAtLimit : 1
        }
        XCTAssertEqual(ran.count, 2)
        XCTAssertNil(result.daemonImports)
        XCTAssertEqual(result.checksDryRun, false)
        XCTAssertTrue(result.timedOut)
        let pending = PendingHealth(
            fromBuild: "1", toBuild: "2", armedUTC: "2027-01-15T08:00:00Z", installedApp: "/tmp/Downtimer.app"
        )
        let report = HealthReport(
            build: "2", menubarUTC: "2027-01-15T08:00:04Z", daemonImports: result.daemonImports,
            checksDryRun: result.checksDryRun, failures: result.failures, timedOut: result.timedOut
        )
        guard case .unhealthy = UpdateHealth.judge(
            pending: pending, report: report, now: ISO8601DateFormatter().date(from: "2027-01-15T08:01:00Z")!
        ) else { return XCTFail("a definite false is a failure") }
    }

    /// Item 8: a renamed copy's first update, armed in the shared folder, holds this copy's
    /// staging, offer and install like its own; another copy's record there does not.
    func testARenamedCopysFirstUpdateHoldsItsStagingAndInstall() throws {
        let app = root.appendingPathComponent("Applications/Downtimer 2.app")
        try makeBundle(app, build: "20261201.0000")
        let layout = UpdateLayout(installedApp: app)
        let shared = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
        try FileManager.default.createDirectory(at: shared.directory, withIntermediateDirectories: true)
        let now = ISO8601DateFormatter().string(from: Date())
        let ours = PendingHealth(fromBuild: "20261101.0000", toBuild: "20261201.0000", armedUTC: now,
                                 installedApp: app.path)
        try JSONEncoder().encode(ours).write(to: shared.pendingHealth)
        XCTAssertNotNil(UpdateHealth.anyInFlight(layout: layout, now: Date()))
        let theirs = PendingHealth(fromBuild: "20261101.0000", toBuild: "20261201.0000", armedUTC: now,
                                   installedApp: shared.installedApp.path)
        try JSONEncoder().encode(theirs).write(to: shared.pendingHealth)
        XCTAssertNil(UpdateHealth.anyInFlight(layout: layout, now: Date()))
    }

    /// Low: a response with any `Content-Encoding` but `identity` is refused before its body.
    func testAResponseWithAContentEncodingIsRefusedBeforeItsBody() throws {
        let url = URL(string: "https://updates.example.com/a.zip")!
        func response(_ headers: [String: String]) -> HTTPURLResponse {
            HTTPURLResponse(url: url, statusCode: 200, httpVersion: "HTTP/1.1", headerFields: headers)!
        }
        XCTAssertThrowsError(try CappedTransfer.check(response(["Content-Encoding": "gzip"]), url: url, maximumBytes: 10))
        XCTAssertNoThrow(try CappedTransfer.check(response(["Content-Encoding": "identity"]), url: url, maximumBytes: 10))
        XCTAssertNoThrow(try CappedTransfer.check(response([:]), url: url, maximumBytes: 10))
    }

    /// Low: a recovery reads launchd's job after the swap, when the old bundle's executable is in
    /// `previous/` or still in `staged/`; that job runs this copy's old build, so it is kickstarted.
    @MainActor
    func testARecoveryTakesLaunchdsJobFromTheOldBundlesNewPlace() throws {
        let harness = try OfferHarness(test: self, preferences: [:], writesPending: true)
        let layout = harness.layout
        try interruptAfterTheSwap(layout)
        harness.launchdExecutable = layout.previousApp.appendingPathComponent("Contents/MacOS/Downtimer").path
        harness.offer.recoverInterruptedInstall()
        XCTAssertEqual(harness.relaunchedExecutables,
                       [layout.installedApp.appendingPathComponent("Contents/MacOS/Downtimer").path])
    }

    /// Low: a process older than the installed build neither stages nor offers that build.
    @MainActor
    func testAProcessOlderThanTheInstalledBuildNeitherStagesNorOffersIt() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        try FileManager.default.removeItem(at: harness.layout.installedApp)
        try makeBundle(harness.layout.installedApp, build: "20261212.1200")
        await harness.offer.check()
        XCTAssertEqual(harness.transport.downloads, 0, harness.offer.note)
        try stage(build: "20261212.1200", in: harness.layout)
        harness.offer.refresh()
        XCTAssertFalse(harness.offer.isStaged)
    }

    /// Low: the kickstart and the `open` each answer well inside the menubar's deadline.
    func testTheRelaunchCommandsAnswerWithinTheMenubarDeadline() {
        XCTAssertLessThan(2 * UpdateOffer.relaunchLimit, UpdateHealth.menubarDeadline)
    }

    /// The crash just after a swap: build 20261212.1200 installed, the running 20261201.0000 still
    /// in `staged/`, and the journal naming both.
    func interruptAfterTheSwap(_ layout: UpdateLayout) throws {
        try FileManager.default.createDirectory(
            at: layout.stagedApp.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try FileManager.default.moveItem(at: layout.installedApp, to: layout.stagedApp)
        try makeBundle(layout.installedApp, build: "20261212.1200")
        let intent = InstallIntent(fromBuild: "20261201.0000", toBuild: "20261212.1200",
                                   startedUTC: ISO8601DateFormatter().string(from: Date()))
        try JSONEncoder().encode(intent).write(to: layout.installIntent)
    }

    // MARK: - Round 6 review

    /// Item 1: an install put back after arming failed clears its journal only through the
    /// commit, so a flush that fails keeps it, and the next recovery commits it.
    func testAPutBackInstallClearsItsJournalOnlyThroughTheCommit() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let staged = layout.stagedApp.deletingLastPathComponent().path
        installer.flush = { url in url.path == staged ? "fixture: refused" : nil }
        guard case .failed = installer.install(signing: acceptAll, arm: { _, _ in "fixture: no agent" }) else {
            return XCTFail("not put back")
        }
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertNotNil(installer.interruptedInstall(), "kept while the put-back is not durable")
        installer.flush = { _ in nil }
        XCTAssertNotNil(installer.recover(arm: { _, _ in XCTFail("armed"); return nil }))
        XCTAssertNil(installer.interruptedInstall())
        XCTAssertEqual(build(at: layout.stagedApp), "2")
    }

    /// Item 1: an install swapped back because the previous version could not be kept clears
    /// its journal only through the commit too.
    func testASwappedBackInstallClearsItsJournalOnlyThroughTheCommit() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let previous = layout.previousApp.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: previous, withIntermediateDirectories: true)
        try FileManager.default.setAttributes([.posixPermissions: 0o555], ofItemAtPath: previous.path)
        let staged = layout.stagedApp.deletingLastPathComponent().path
        installer.flush = { url in url.path == staged ? "fixture: refused" : nil }
        let outcome = installer.install(signing: acceptAll, arm: { _, _ in XCTFail("armed"); return nil })
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: previous.path)
        guard case .failed = outcome else { return XCTFail("\(outcome)") }
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertNotNil(installer.interruptedInstall(), "kept while the swap back is not durable")
    }

    /// Item 2: when the install's commit failed and the watcher then accepted the build, the
    /// recovery commits without arming again, so the passing report stays.
    func testARecoveryCommitsAHealthyAttemptWithoutArmingAgain() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var failing = true
        installer.flush = { url in
            failing && url.path == layout.directory.path && self.build(at: layout.installedApp) == "2"
                ? "fixture: refused" : nil
        }
        guard case .swapped = installer.install(signing: acceptAll, arm: { from, to in
            UpdateHealth.arm(layout: layout, fromBuild: from, toBuild: to, now: Date(), uptime: nil) { _ in nil }
        }) else { return XCTFail("no install") }
        XCTAssertNotNil(installer.interruptedInstall())
        // The watcher accepted the build and removed its records.
        try FileManager.default.removeItem(at: layout.pendingHealth)
        try FileManager.default.removeItem(at: layout.rollbackAgent)
        UpdateHealth.write(HealthReport(build: "2", menubarUTC: ISO8601DateFormatter().string(from: Date()),
                                        daemonImports: true, checksDryRun: true, failures: []), in: layout)
        failing = false
        XCTAssertNotNil(installer.recover(arm: { _, _ in XCTFail("armed again"); return nil },
                                          ensureWatcher: { XCTFail("a watcher for a passed check"); return nil }))
        XCTAssertNil(installer.interruptedInstall())
        XCTAssertEqual(UpdateHealth.report(in: layout)?.daemonImports, true, "the passing report stays")
        XCTAssertNil(UpdateHealth.pending(in: layout))
    }

    /// Item 3: a relaunch command stopped at its limit was started and its outcome is unknown:
    /// no fallback to a second copy, and this copy quits rather than undoing under it.
    func testARelaunchCommandStoppedAtItsLimitCountsAsStarted() {
        let installed = URL(fileURLWithPath: "/Applications/Downtimer.app")
        for plan in [UpdateOffer.RelaunchPlan.kickstartLaunchdCopy, .openNewCopy] {
            var ran: [String] = []
            var terminated = false
            let failure = UpdateOffer.carryOut(plan, installed: installed, run: { executable, _ in
                ran.append(executable)
                return UpdateHealth.stoppedAtLimit
            }, terminate: { terminated = true }, exitForKeepAlive: {})
            XCTAssertNil(failure, "\(plan)")
            XCTAssertTrue(terminated, "\(plan)")
            XCTAssertEqual(ran.count, 1, "no fallback: \(ran)")
        }
    }

    /// Item 4, refuted: only this copy's own `previous/` and `staged/` are read as its installed
    /// bundle, so another copy's old bundle, in the folder every copy shared, opens a new copy.
    func testAnotherCopysOldBundleIsNotTakenAsThisCopys() {
        let layout = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer 2.app"))
        let shared = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
        let theirs = shared.previousApp.appendingPathComponent("Contents/MacOS/Downtimer").path
        XCTAssertEqual(UpdateOffer.asInstalled(theirs, layout: layout), theirs)
        XCTAssertEqual(UpdateOffer.relaunchPlan(serviceName: nil, launchdExecutable: theirs,
                                                installed: layout.installedApp), .openNewCopy)
    }

    /// Item 5: arming again for a watcher that was not running keeps the install's attempt ID,
    /// so one install's timeouts are one strike.
    func testArmingAgainKeepsTheInstallsAttemptID() throws {
        let layout = try installedLayout()
        let first = Date(timeIntervalSince1970: 1_800_000_000)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: first, uptime: nil) { _ in nil })
        let armed = try XCTUnwrap(UpdateHealth.pending(in: layout))
        XCTAssertNil(UpdateHealth.ensureWatcher(layout: layout, isRunning: { false }, launch: { _ in nil },
                                                now: first.addingTimeInterval(600)))
        let again = try XCTUnwrap(UpdateHealth.pending(in: layout))
        XCTAssertNotEqual(again.armedUTC, armed.armedUTC)
        XCTAssertEqual(again.attemptID, armed.attemptID)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        _ = installer.recordVerdict(build: "2", cause: .timedOut, attempt: armed)
        _ = installer.recordVerdict(build: "2", cause: .timedOut, attempt: again)
        XCTAssertEqual(installer.refusedBuilds(), [], "one install is one strike")
    }

    /// Item 6: a feed response older than the recorded listing changes neither the listing nor
    /// the withdrawals.
    @MainActor
    func testASupersededFeedResponseWithdrawsNothing() async throws {
        let feedURL = URL(string: "https://updates.example.com/index.xml")!
        let harness = try OfferHarness(test: self, preferences: [UpdatePreferences.feedURLKey: feedURL.absoluteString])
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        let installer = UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
        XCTAssertTrue(installer.writeListing(["20261212.1200"], feedURL: feedURL, fetched: Date().addingTimeInterval(60)))
        harness.transport.feed = Data(UpdaterTests.feed(items: []).utf8)
        await harness.offer.check()
        XCTAssertEqual(installer.stagedRecord()?.build, "20261212.1200")
        XCTAssertEqual(installer.withdrawnBuilds(), [])
        XCTAssertEqual(installer.feedListings()[feedURL.absoluteString]?.builds, ["20261212.1200"])
    }

    /// Item 7: a listing dated further ahead than the clock skew is written over, so it does not
    /// hold new builds off until the clock catches up.
    @MainActor
    func testAFutureDatedListingDoesNotHoldStagingOff() async throws {
        let feedURL = URL(string: "https://updates.example.com/index.xml")!
        let harness = try OfferHarness(test: self, preferences: [UpdatePreferences.feedURLKey: feedURL.absoluteString])
        let installer = UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
        try FileManager.default.createDirectory(at: harness.layout.directory, withIntermediateDirectories: true)
        XCTAssertTrue(installer.writeListing([], feedURL: feedURL, fetched: Date().addingTimeInterval(3_600)))
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
    }

    /// Low: at launch, a recovery that armed and reported for this build is not followed by a
    /// second watcher start, whose arming again would delete the report just written.
    @MainActor
    func testALaunchRecoveryThatReportedStartsNoSecondWatcher() throws {
        let harness = try OfferHarness(test: self, preferences: [:], writesPending: true)
        let layout = harness.layout
        try FileManager.default.createDirectory(
            at: layout.stagedApp.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try makeBundle(layout.stagedApp, build: "20261101.0000")
        let intent = InstallIntent(fromBuild: "20261101.0000", toBuild: "20261201.0000",
                                   startedUTC: ISO8601DateFormatter().string(from: Date()))
        try JSONEncoder().encode(intent).write(to: layout.installIntent)
        harness.offer.recoverInterruptedInstall()
        XCTAssertEqual(UpdateHealth.report(in: layout)?.build, "20261201.0000")
        harness.offer.ensureWatcherIfPending()
        XCTAssertEqual(harness.watcherStarts, 0)
    }

    // MARK: - Round 7 review

    /// Item 1: a recovery that finds the failed build put back with its verdict unrecorded
    /// records the verdict first, rather than restaging that build and disarming its marker.
    func testARecoveryRecordsAnUnrecordedVerdictBeforePuttingBack() throws {
        let layout = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
        try makeBundle(layout.installedApp, build: "1")
        try makeBundle(layout.previousApp, build: "2")
        let now = ISO8601DateFormatter().string(from: Date())
        var pending = PendingHealth(fromBuild: "1", toBuild: "2", armedUTC: now, installedApp: layout.installedApp.path)
        pending.unrecordedVerdict = "failed"
        try JSONEncoder().encode(pending).write(to: layout.pendingHealth)
        try JSONEncoder().encode(InstallIntent(fromBuild: "1", toBuild: "2", startedUTC: now)).write(to: layout.installIntent)
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertNotNil(installer.recover(arm: { _, _ in XCTFail("armed"); return nil }))
        XCTAssertEqual(installer.refusedBuilds(), ["2"])
        XCTAssertNil(UpdateHealth.pending(in: layout))
        XCTAssertNotEqual(build(at: layout.stagedApp), "2", "the failed build is not staged again")
        XCTAssertNil(installer.interruptedInstall())
    }

    /// Item 2: a relaunch that started nothing while a light holds a run lock is recorded on the
    /// attempt under `update.lock`, and the watcher finishes the undo without a verdict.
    func testARelaunchFailureWhileALightRunsIsUndoneByTheWatcherWithoutAVerdict() throws {
        let layout = try installedLayout()
        let armed = Date()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed, uptime: nil) { _ in nil })
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let held = try holdLock("apple")
        XCTAssertNotNil(installer.undoAfterFailedRelaunch(attempt: attempt))
        close(held)
        XCTAssertEqual(UpdateHealth.pending(in: layout)?.relaunchFailed, true)
        XCTAssertEqual(build(at: layout.installedApp), "2")
        _ = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { armed.addingTimeInterval(600) }, sleep: { _ in },
            stopFailedCopies: {}, relaunch: { _ in XCTFail("relaunched") }, uptime: { nil }
        )
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertEqual(build(at: layout.stagedApp), "2")
        XCTAssertEqual(installer.timedOutBuilds(), [])
        XCTAssertEqual(installer.refusedBuilds(), [])
        XCTAssertNil(UpdateHealth.pending(in: layout))
    }

    /// Item 3: a recovery takes an `unprobed` report the watcher accepted as passed, and only a
    /// report from after the install started.
    func testARecoveryCommitsAnUnprobedAcceptedAttemptWithoutArmingAgain() throws {
        for stale in [false, true] {
            try? FileManager.default.removeItem(at: root.appendingPathComponent("Applications"))
            let layout = try stagedLayout(installed: "1", staged: "2")
            var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
            var failing = true
            installer.flush = { url in
                failing && url.path == layout.directory.path && self.build(at: layout.installedApp) == "2"
                    ? "fixture: refused" : nil
            }
            guard case .swapped = installer.install(signing: acceptAll, arm: { from, to in
                UpdateHealth.arm(layout: layout, fromBuild: from, toBuild: to, now: Date(), uptime: nil) { _ in nil }
            }) else { return XCTFail("no install") }
            try FileManager.default.removeItem(at: layout.pendingHealth)
            try FileManager.default.removeItem(at: layout.rollbackAgent)
            let up = Date().addingTimeInterval(stale ? -3_600 : 1)
            var report = HealthReport(build: "2", menubarUTC: ISO8601DateFormatter().string(from: up),
                                      daemonImports: nil, checksDryRun: nil, failures: ["not probed"])
            report.unprobed = true
            UpdateHealth.write(report, in: layout)
            failing = false
            var arms = 0
            XCTAssertNotNil(installer.recover(arm: { _, _ in arms += 1; return nil }))
            XCTAssertEqual(arms, stale ? 1 : 0, "stale: \(stale)")
            XCTAssertNil(installer.interruptedInstall())
        }
    }

    /// Item 3: a recovery that arms in a process that reported before reports again, since the
    /// arming removed that report.
    @MainActor
    func testARecoveryThatArmsReportsAgainInTheSameProcess() async throws {
        let harness = try OfferHarness(test: self, preferences: [:], writesPending: true)
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000",
                                      now: Date()) { _ in nil })
        harness.offer.reportHealthIfPending()
        let deadline = Date().addingTimeInterval(5)
        while UpdateHealth.report(in: layout)?.isFinal != true, Date() < deadline {
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        try FileManager.default.removeItem(at: layout.pendingHealth)
        try FileManager.default.removeItem(at: layout.healthReport)
        try FileManager.default.createDirectory(
            at: layout.stagedApp.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try makeBundle(layout.stagedApp, build: "20261101.0000")
        let intent = InstallIntent(fromBuild: "20261101.0000", toBuild: "20261201.0000",
                                   startedUTC: ISO8601DateFormatter().string(from: Date()))
        try JSONEncoder().encode(intent).write(to: layout.installIntent)
        harness.offer.recoverInterruptedInstall()
        XCTAssertEqual(UpdateHealth.report(in: layout)?.build, "20261201.0000")
    }

    /// Item 4: probes that finished after their deadline are a timeout, however the watcher
    /// found them afterwards.
    func testAProbeFinishedPastItsDeadlineIsATimeout() {
        let armed = Date(timeIntervalSince1970: 1_800_000_000)
        let formatter = ISO8601DateFormatter()
        let pending = PendingHealth(fromBuild: "1", toBuild: "2", armedUTC: formatter.string(from: armed),
                                    installedApp: "/tmp/Downtimer.app")
        let up = armed.addingTimeInterval(4)
        var report = HealthReport(build: "2", menubarUTC: formatter.string(from: up),
                                  daemonImports: true, checksDryRun: true, failures: [])
        report.probedUTC = formatter.string(from: up.addingTimeInterval(UpdateHealth.probeDeadline + 10))
        guard case .timedOut = UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(600))
        else { return XCTFail("a late pass passed") }
        report.probedUTC = formatter.string(from: up.addingTimeInterval(20))
        XCTAssertEqual(UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(600)), .healthy)
    }

    /// Item 5: a probe that ignores the terminate signal is killed and reaped before `run`
    /// returns, so the next probe does not start beside it.
    func testAProbeThatIgnoresTerminateIsKilled() throws {
        let pidFile = root.appendingPathComponent("probe.pid")
        let status = UpdateHealth.run("/bin/sh", [
            "-c", "echo $$ > '\(pidFile.path)'; trap '' TERM; while :; do sleep 0.1; done",
        ], limit: 0.5)
        XCTAssertEqual(status, UpdateHealth.stoppedAtLimit)
        let pid = try XCTUnwrap(pid_t(String(contentsOf: pidFile, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines)))
        defer { kill(pid, SIGKILL) }
        XCTAssertEqual(kill(pid, 0), -1, "still running")
    }

    /// Item 6: a staged move that fails does not raise the feed's floor.
    @MainActor
    func testAFailedStagedMoveDoesNotRaiseTheFloor() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ])
        try FileManager.default.createDirectory(at: harness.layout.directory, withIntermediateDirectories: true)
        try Data().write(to: harness.layout.stagedApp.deletingLastPathComponent())
        await harness.offer.check()
        XCTAssertFalse(harness.offer.isStaged, harness.offer.note)
        let installer = UpdateInstaller(layout: harness.layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.feedFloors(), [:])
    }

    /// Item 7: the launch's watcher start takes `update.lock`, and skips while it is held.
    @MainActor
    func testALaunchWatcherStartWaitsForTheDirectoryLock() throws {
        let harness = try OfferHarness(test: self, preferences: [:])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000",
                                      now: Date()) { _ in nil })
        let handle = open(layout.directoryLock.path, O_CREAT | O_RDWR, 0o644)
        XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0)
        harness.offer.ensureWatcherIfPending()
        close(handle)
        XCTAssertEqual(harness.watcherStarts, 0)
        harness.offer.ensureWatcherIfPending()
        XCTAssertEqual(harness.watcherStarts, 1)
    }

    /// Low: a rollback flushes its verdict and the folders it changed.
    func testARollbackFlushesItsVerdictAndRemovals() throws {
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date(), uptime: nil) { _ in nil })
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var flushed: [String] = []
        installer.flush = { url in
            flushed.append(url.path)
            return nil
        }
        guard case .swapped = installer.rollBack(cause: .failed, attempt: attempt) else { return XCTFail("no rollback") }
        XCTAssertTrue(flushed.contains(layout.refusedRecord.path), "\(flushed)")
        XCTAssertTrue(flushed.contains(layout.directory.path), "\(flushed)")
        XCTAssertTrue(flushed.contains(layout.installedApp.deletingLastPathComponent().path), "\(flushed)")
    }

    /// Low: a listing's clock skew is measured from the time it is written, so a later fetch
    /// inside the skew stays recorded when a slow, older fetch writes after it.
    func testAListingSkewIsMeasuredFromTheWrite() throws {
        let layout = try installedLayout()
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        let feed = URL(string: "https://updates.example.com/index.xml")!
        XCTAssertTrue(installer.writeListing(["2"], feedURL: feed, fetched: Date().addingTimeInterval(200)))
        XCTAssertFalse(installer.writeListing([], feedURL: feed, fetched: Date().addingTimeInterval(-200)))
    }

    // MARK: - Round 8 review

    /// Item 1, refuted: a recovery that relaunches, as launchd's copy (exit 75) or as a copy
    /// opened by hand whose kickstart exits 0, has armed and started the watcher first, so a new
    /// build that crashes before its menubar is timed out and rolled back.
    @MainActor
    func testARecoveryArmsItsWatcherBeforeRelaunchingSoACrashIsRolledBack() throws {
        for launchdCopy in [true, false] {
            try? FileManager.default.removeItem(at: root.appendingPathComponent("Applications"))
            let harness = try OfferHarness(test: self, preferences: [:], writesPending: true)
            let layout = harness.layout
            try interruptAfterTheSwap(layout)
            var armedAtRelaunch: PendingHealth?
            var agentAtRelaunch = false
            var started: [String] = []
            harness.onRelaunch = {
                armedAtRelaunch = UpdateHealth.pending(in: layout)
                agentAtRelaunch = FileManager.default.fileExists(atPath: layout.rollbackAgent.path)
                // The live relaunch, as launchd's copy or as a hand copy whose kickstart worked.
                let plan: UpdateOffer.RelaunchPlan = launchdCopy ? .exitForKeepAlive : .kickstartLaunchdCopy
                XCTAssertNil(UpdateOffer.carryOut(plan, installed: layout.installedApp, run: { executable, _ in
                    started.append(executable)
                    return 0
                }, terminate: { started.append("terminate") }, exitForKeepAlive: { started.append("exit 75") }))
            }
            harness.offer.recoverInterruptedInstall()
            XCTAssertEqual(started.last, launchdCopy ? "exit 75" : "terminate")
            let pending = try XCTUnwrap(armedAtRelaunch, "armed before the relaunch")
            XCTAssertEqual(pending.toBuild, "20261212.1200")
            XCTAssertTrue(agentAtRelaunch, "the watcher's agent was written and launched before the relaunch")
            XCTAssertEqual(harness.armed, ["20261201.0000 -> 20261212.1200"])
            // The new build crashes before its menubar: no report. The watcher times it out.
            let armed = try XCTUnwrap(ISO8601DateFormatter().date(from: pending.armedUTC))
            let outcome = UpdateHealth.watch(
                layout: layout, lockDirectory: lockDirectory, now: { armed.addingTimeInterval(60) },
                sleep: { _ in }, stopFailedCopies: {}, relaunch: { _ in }, uptime: { nil }
            )
            guard case .rolledBack = outcome else { return XCTFail("\(outcome)") }
            XCTAssertEqual(build(at: layout.installedApp), "20261201.0000")
            XCTAssertEqual(UpdateInstaller(layout: layout, lockDirectory: lockDirectory).timedOutBuilds(),
                           ["20261212.1200"])
        }
    }

    /// Low: the `relaunchFailed` undo stops once the new build has reported, since it started
    /// another way; the watcher judges it instead.
    func testARelaunchFailureUndoStopsOnceTheBuildReported() throws {
        let layout = try installedLayout()
        let armed = Date()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: armed, uptime: nil) { _ in nil })
        var pending = try XCTUnwrap(UpdateHealth.pending(in: layout))
        pending.relaunchFailed = true
        try JSONEncoder().encode(pending).write(to: layout.pendingHealth)
        UpdateHealth.write(HealthReport(build: "2", menubarUTC: ISO8601DateFormatter().string(from: armed),
                                        daemonImports: true, checksDryRun: true, failures: []), in: layout)
        let outcome = UpdateHealth.watch(
            layout: layout, lockDirectory: lockDirectory, now: { armed.addingTimeInterval(5) }, sleep: { _ in },
            stopFailedCopies: {}, relaunch: { _ in }, uptime: { nil }
        )
        XCTAssertEqual(outcome, .healthy)
        XCTAssertEqual(build(at: layout.installedApp), "2")
    }

    /// Low: a probe stopped at its limit is killed with its process group, so a grandchild that
    /// ignores the terminate signal does not run on.
    func testAStoppedProbesGrandchildIsKilledToo() throws {
        let pidFile = root.appendingPathComponent("grandchild.pid")
        let status = UpdateHealth.run("/bin/sh", [
            "-c", "/bin/sh -c 'trap \"\" TERM; echo $$ > \"\(pidFile.path)\"; while :; do sleep 0.1; done' & "
                + "trap '' TERM; wait",
        ], limit: 0.5)
        XCTAssertEqual(status, UpdateHealth.stoppedAtLimit)
        let pid = try XCTUnwrap(pid_t(String(contentsOf: pidFile, encoding: .utf8)
            .trimmingCharacters(in: .whitespacesAndNewlines)))
        defer { kill(pid, SIGKILL) }
        Thread.sleep(forTimeInterval: 0.2)
        XCTAssertEqual(kill(pid, 0), -1, "the grandchild still runs")
    }

    /// Low: a rollback flushes its verdict before the swap, and the marks it and the undo leave on
    /// the pending record are flushed too.
    func testVerdictsAndMarksAreFlushedBeforeTheyAreReliedOn() throws {
        let layout = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "1", toBuild: "2", now: Date(), uptime: nil) { _ in nil })
        let attempt = try XCTUnwrap(UpdateHealth.pending(in: layout))
        var installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        var flushed: [(path: String, installed: String?)] = []
        installer.flush = { url in
            flushed.append((url.path, self.build(at: layout.installedApp)))
            return nil
        }
        let held = try holdLock("apple")
        XCTAssertNotNil(installer.undoAfterFailedRelaunch(attempt: attempt))
        close(held)
        XCTAssertTrue(flushed.contains { $0.path == layout.pendingHealth.path }, "the relaunchFailed mark: \(flushed)")
        flushed = []
        guard case .swapped = installer.rollBack(cause: .failed, attempt: attempt) else { return XCTFail("no rollback") }
        XCTAssertTrue(flushed.contains { $0.path == layout.refusedRecord.path && $0.installed == "2" },
                      "the verdict before the swap: \(flushed)")
        // A verdict that cannot be written: the mark on the record is flushed.
        try FileManager.default.removeItem(at: root.appendingPathComponent("Applications"))
        let second = try installedLayout()
        XCTAssertNil(UpdateHealth.arm(layout: second, fromBuild: "1", toBuild: "2", now: Date(), uptime: nil) { _ in nil })
        let again = try XCTUnwrap(UpdateHealth.pending(in: second))
        try FileManager.default.createDirectory(at: second.refusedRecord, withIntermediateDirectories: true)
        flushed = []
        _ = installer.rollBack(cause: .failed, attempt: again)
        XCTAssertEqual(UpdateHealth.pending(in: second)?.unrecordedVerdict, "failed")
        XCTAssertTrue(flushed.contains { $0.path == second.pendingHealth.path }, "the unrecorded mark: \(flushed)")
    }

    /// Low: the launch's watcher check waits briefly for `update.lock` rather than skipping.
    @MainActor
    func testALaunchWatcherCheckWaitsBrieflyForTheLock() throws {
        let harness = try OfferHarness(test: self, preferences: [:])
        let layout = harness.layout
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        XCTAssertNil(UpdateHealth.arm(layout: layout, fromBuild: "20261101.0000", toBuild: "20261201.0000",
                                      now: Date()) { _ in nil })
        let handle = open(layout.directoryLock.path, O_CREAT | O_RDWR, 0o644)
        XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0)
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.3) { close(handle) }
        harness.offer.ensureWatcherIfPending()
        XCTAssertEqual(harness.watcherStarts, 1)
    }

    /// Low: a restart whose relaunch started nothing schedules the daily look again.
    @MainActor
    func testARelaunchThatStartsNothingSchedulesTheDailyLookAgain() async throws {
        let harness = try OfferHarness(test: self, preferences: [
            UpdatePreferences.feedURLKey: "https://updates.example.com/index.xml",
        ], writesPending: true)
        harness.offer.start()
        await harness.offer.check()
        XCTAssertTrue(harness.offer.isStaged, harness.offer.note)
        harness.relaunchFailure = "open -n exited 1"
        harness.offer.restart()
        XCTAssertTrue(harness.offer.dailyLookIsScheduled)
    }

    // MARK: - Fixtures

    var lockDirectory: URL { root.appendingPathComponent("support") }
    var acceptAll: FakeSigning { FakeSigning(running: Self.team, facts: .accepted(Self.team)) }

    /// A bundle shaped like Downtimer's: Info.plist, the main executable and the nested checks app.
    /// `machO` copies `/usr/bin/true` in as the executables, so `codesign` can sign the fixture.
    @discardableResult
    func makeBundle(_ url: URL, build: String, machO: Bool = false) throws -> URL {
        let files = FileManager.default
        let checks = url.appendingPathComponent("Contents/Helpers/Downtimer Checks.app")
        for directory in ["Contents/MacOS", "Contents/Resources/daemon"] {
            try files.createDirectory(at: url.appendingPathComponent(directory), withIntermediateDirectories: true)
        }
        try files.createDirectory(at: checks.appendingPathComponent("Contents/MacOS"), withIntermediateDirectories: true)
        try Self.plist([
            "CFBundleIdentifier": AppIdentity.mainBundleIdentifier, "CFBundleVersion": build,
            "CFBundleExecutable": "Downtimer", "CFBundlePackageType": "APPL",
        ]).write(to: url.appendingPathComponent("Contents/Info.plist"))
        try Self.plist([
            "CFBundleIdentifier": AppIdentity.checksBundleIdentifier, "CFBundleVersion": build,
            "CFBundleExecutable": "DowntimerChecks", "CFBundlePackageType": "APPL",
        ]).write(to: checks.appendingPathComponent("Contents/Info.plist"))
        for executable in [
            url.appendingPathComponent("Contents/MacOS/Downtimer"),
            url.appendingPathComponent(AppIdentity.checksBundleProgram),
        ] {
            if machO {
                try files.copyItem(at: URL(fileURLWithPath: "/usr/bin/true"), to: executable)
            } else {
                try Data("#!/bin/sh\nexit 0\n".utf8).write(to: executable)
            }
            try files.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
        }
        return url
    }

    func stage(build: String, in layout: UpdateLayout) throws {
        try? FileManager.default.removeItem(at: layout.stagedApp)
        try makeBundle(layout.stagedApp, build: build)
        let record = StagedRecord(build: build, shortVersion: "0.2.0", stagedUTC: "2026-12-12T00:00:00Z")
        try JSONEncoder().encode(record).write(to: layout.stagedRecord)
    }

    func stagedLayout(installed: String, staged: String) throws -> UpdateLayout {
        let layout = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
        try makeBundle(layout.installedApp, build: installed)
        try stage(build: staged, in: layout)
        return layout
    }

    /// Build 2 installed with build 1 kept as previous, which is where an armed update leaves it.
    func installedLayout(previous: Bool = true, installedBuild: String = "2") throws -> UpdateLayout {
        let layout = UpdateLayout(installedApp: root.appendingPathComponent("Applications/Downtimer.app"))
        try makeBundle(layout.installedApp, build: installedBuild)
        if previous { try makeBundle(layout.previousApp, build: "1") }
        try FileManager.default.createDirectory(at: layout.directory, withIntermediateDirectories: true)
        return layout
    }

    func build(at bundle: URL) -> String? {
        NSDictionary(contentsOf: bundle.appendingPathComponent("Contents/Info.plist"))?["CFBundleVersion"] as? String
    }

    /// Takes `checks.lock` the way a waiting daemon does: `flock`, shared, on its own descriptor.
    func holdChecksLock() throws -> Int32 {
        try FileManager.default.createDirectory(at: lockDirectory, withIntermediateDirectories: true)
        let path = lockDirectory.appendingPathComponent(UpdateRunLocks.checksLockName).path
        let handle = open(path, O_CREAT | O_RDWR, 0o644)
        XCTAssertGreaterThanOrEqual(handle, 0)
        XCTAssertEqual(flock(handle, LOCK_SH | LOCK_NB), 0)
        return handle
    }

    /// Takes a light's run lock the way the daemon does: `flock`, exclusive, on its own descriptor.
    func holdLock(_ light: String) throws -> Int32 {
        try FileManager.default.createDirectory(at: lockDirectory, withIntermediateDirectories: true)
        let handle = open(RunLock.url(light: light, directory: lockDirectory).path, O_CREAT | O_RDWR, 0o644)
        XCTAssertGreaterThanOrEqual(handle, 0)
        XCTAssertEqual(flock(handle, LOCK_EX | LOCK_NB), 0)
        return handle
    }

    static func plist(_ values: [String: Any]) throws -> Data {
        try PropertyListSerialization.data(fromPropertyList: values, format: .xml, options: 0)
    }

    static func feed(items: [String]) -> String {
        """
        <?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0" xmlns:sparkle="\(UpdateFeed.sparkleNamespace)">
          <channel><title>Downtimer</title>
        \(items.joined(separator: "\n"))
          </channel>
        </rss>
        """
    }

    static func item(
        build: String, minimum: String = "13.0", url: String = "https://updates.example.com/a.zip",
        length: Int = 10, signature: String = "c2ln"
    ) -> String {
        """
            <item><title>Downtimer</title>
              <sparkle:version>\(build)</sparkle:version>
              <sparkle:shortVersionString>0.2.0</sparkle:shortVersionString>
              <sparkle:minimumSystemVersion>\(minimum)</sparkle:minimumSystemVersion>
              <enclosure url="\(url)" length="\(length)" type="application/octet-stream" sparkle:edSignature="\(signature)"/>
            </item>
        """
    }

    @discardableResult
    static func run(_ executable: String, _ arguments: [String]) -> Int32 {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        guard (try? process.run()) != nil else { return -1 }
        process.waitUntilExit()
        return process.terminationStatus
    }

    /// The port from `Serving HTTP on 127.0.0.1 port 54321 ...`, read before the first request.
    static func servedPort(_ handle: FileHandle) -> Int? {
        var text = ""
        let deadline = Date().addingTimeInterval(10)
        while Date() < deadline {
            let chunk = handle.availableData
            guard !chunk.isEmpty else { return nil }
            text += String(decoding: chunk, as: UTF8.self)
            if let range = text.range(of: #"port (\d+)"#, options: .regularExpression) {
                return Int(text[range].dropFirst("port ".count))
            }
        }
        return nil
    }
}

struct FakeSigning: SigningReader {
    let running: String?
    let facts: SigningFacts

    func runningTeamIdentifier() -> String? { running }
    func check(bundle: URL, requirement: String) -> SigningFacts { facts }
}

extension SigningFacts {
    static func accepted(_ team: String) -> SigningFacts {
        SigningFacts(valid: true, teamIdentifier: team, failure: nil)
    }
}

final class FakePreferences: PreferenceStore {
    private var values: [String: Any]
    private let forced: Set<String>

    init(_ values: [String: Any], forced: Set<String> = []) {
        self.values = values
        self.forced = forced
    }

    func object(forKey defaultName: String) -> Any? { values[defaultName] }
    func set(_ value: Any?, forKey defaultName: String) { values[defaultName] = value }
    func removeObject(forKey defaultName: String) { values[defaultName] = nil }
    func objectIsForced(forKey key: String) -> Bool { forced.contains(key) }
}

/// Serves one feed and one archive from memory, and counts what was asked.
final class FakeTransport: UpdateTransport, @unchecked Sendable {
    /// Replaceable, so a test can withdraw a build or serve an older copy of the feed.
    var feed: Data
    let archive: Data
    private(set) var fetches = 0
    private(set) var downloads = 0
    /// Every feed URL asked, in order, so a test can tell which layer's feed was read.
    private(set) var fetchedURLs: [URL] = []

    init(feed: Data, archive: Data) {
        self.feed = feed
        self.archive = archive
    }

    /// Awaited after a fetch is counted, so a test can hold a look open while it asks again.
    var beforeFetch: (@Sendable () async -> Void)?

    func fetch(_ url: URL, maximumBytes: Int) async throws -> Data {
        fetches += 1
        fetchedURLs.append(url)
        await beforeFetch?()
        guard feed.count <= maximumBytes else { throw TransportError(description: "past the limit") }
        return feed
    }

    /// Runs during the download, as another process would while this one awaits it.
    var duringDownload: (() throws -> Void)?

    func download(_ url: URL, to destination: URL, maximumBytes: Int) async throws {
        downloads += 1
        guard archive.count <= maximumBytes else { throw TransportError(description: "past the limit") }
        try duringDownload?()
        try archive.write(to: destination)
    }
}

/// Holds a fake fetch until a test opens it.
actor FetchGate {
    private var isOpen = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    func wait() async {
        guard !isOpen else { return }
        await withCheckedContinuation { waiting.append($0) }
    }

    func open() {
        isOpen = true
        waiting.forEach { $0.resume() }
        waiting = []
    }
}

/// An `UpdateOffer` over fixture bundles: build 20261201.0000 installed, a feed offering
/// 20261212.1200, an archive signed with the RFC key, and an unpack that lays down a fixture app.
@MainActor
final class OfferHarness {
    let layout: UpdateLayout
    let transport: FakeTransport
    let defaults: FakePreferences
    var relaunched: [URL] = []
    var armed: [String] = []
    var logged: [String] = []
    /// The installed copy's owner as the updater reads it; this user's unless a test says root.
    var ownerID: UInt32
    var management: UpdateManagement.Verdict = .unmanaged
    var managementAsks = 0
    /// What the password prompt answers, and the scripts it was shown.
    var elevation: UpdateHandover.Elevation = .declined
    var ownerAfterElevation: UInt32?
    var elevated: [String] = []
    /// How often the offer asked for the pending check's watcher, and what that answers.
    var watcherStarts = 0
    /// What the relaunch answers, the executables it was handed, and launchd's job's executable.
    var relaunchFailure: String?
    var relaunchedExecutables: [String?] = []
    var launchdExecutable: String?
    var watcherFailure: String?
    /// Runs as the relaunch starts, so a test can look at the folder at that moment.
    var onRelaunch: (() -> Void)?
    nonisolated static let userID: UInt32 = 501
    private(set) var offer: UpdateOffer!

    init(
        test: UpdaterTests, preferences: [String: Any], forced: Set<String> = [], busy: Bool = false,
        armFailure: String? = nil, ownerID: UInt32 = OfferHarness.userID, sealedFeedURL: String? = nil,
        writesPending: Bool = false
    ) throws {
        self.ownerID = ownerID
        defaults = FakePreferences(preferences, forced: forced)
        layout = UpdateLayout(installedApp: test.root.appendingPathComponent("Applications/Downtimer.app"))
        try test.makeBundle(layout.installedApp, build: "20261201.0000")
        let archive = Data("fixture archive".utf8)
        let key = try Curve25519.Signing.PrivateKey(rawRepresentation: UpdaterTests.rfcSeed)
        let signature = try key.signature(for: archive).base64EncodedString()
        let feed = UpdaterTests.feed(items: [UpdaterTests.item(
            build: "20261212.1200", length: archive.count, signature: signature
        )])
        transport = FakeTransport(feed: Data(feed.utf8), archive: archive)
        offer = UpdateOffer(environment: UpdateOffer.Environment(
            defaults: defaults,
            installedApp: layout.installedApp,
            runningBuild: "20261201.0000",
            publicKey: UpdaterTests.rfcPublic,
            sealedFeedURL: sealedFeedURL,
            lockDirectory: test.lockDirectory,
            system: ProcessInfo.processInfo.operatingSystemVersion,
            signing: test.acceptAll,
            transport: transport,
            unpack: { _, destination in
                try test.makeBundle(destination.appendingPathComponent("Downtimer.app"), build: "20261212.1200")
            },
            isBusy: { busy },
            arm: { [weak self] layout, from, to in
                self?.armed.append("\(from) -> \(to)")
                guard writesPending else { return armFailure }
                return UpdateHealth.arm(layout: layout, fromBuild: from, toBuild: to, now: Date()) { _ in armFailure }
            },
            relaunch: { [weak self] installed, executable in
                self?.relaunched.append(installed)
                self?.relaunchedExecutables.append(executable)
                self?.onRelaunch?()
                return self?.relaunchFailure
            },
            log: { [weak self] line in self?.logged.append(line) },
            userName: "o'neil",
            userID: Self.userID,
            owner: { [weak self] _ in self?.ownerID },
            management: { [weak self] in
                self?.managementAsks += 1
                return self?.management ?? .unknown("no harness")
            },
            elevate: { [weak self] script in
                guard let self else { return .failed("no harness") }
                elevated.append(script)
                if let after = ownerAfterElevation { self.ownerID = after }
                return elevation
            },
            ensureWatcher: { [weak self] _ in
                self?.watcherStarts += 1
                return self?.watcherFailure
            },
            launchdExecutable: { [weak self] in self?.launchdExecutable }
        ))
    }
}

extension Data {
    init(hex: String) {
        var bytes: [UInt8] = []
        var index = hex.startIndex
        while index < hex.endIndex {
            let next = hex.index(index, offsetBy: 2)
            bytes.append(UInt8(hex[index..<next], radix: 16) ?? 0)
            index = next
        }
        self.init(bytes)
    }
}
