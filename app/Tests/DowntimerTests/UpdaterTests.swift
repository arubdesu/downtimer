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
        XCTAssertEqual(installer.install(signing: acceptAll), .deferred("the git light is running"))
        XCTAssertEqual(build(at: layout.installedApp), "1")
        XCTAssertNotNil(installer.stagedRecord())
        close(held)
        XCTAssertEqual(installer.install(signing: acceptAll), .swapped(note: nil))
        XCTAssertEqual(build(at: layout.installedApp), "2")
        XCTAssertEqual(build(at: layout.previousApp), "1")
        XCTAssertNil(installer.stagedRecord())
        XCTAssertFalse(FileManager.default.fileExists(atPath: layout.stagedApp.path))
    }

    func testExactlyOnePreviousVersionIsKept() throws {
        let layout = try stagedLayout(installed: "1", staged: "2")
        let installer = UpdateInstaller(layout: layout, lockDirectory: lockDirectory)
        XCTAssertEqual(installer.install(signing: acceptAll), .swapped(note: nil))
        try stage(build: "3", in: layout)
        XCTAssertEqual(installer.install(signing: acceptAll), .swapped(note: nil))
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
        XCTAssertEqual(installer.install(signing: acceptAll), .swapped(note: nil))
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
            stopFailedCopies: { stopped += 1 }, relaunch: { relaunched.append($0) }
        )
        XCTAssertEqual(outcome, .rolledBack("build 2's menubar did not come up within 30s"))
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
            stopFailedCopies: {}, relaunch: { _ in }, lockWait: 10
        )
        guard case .rollbackFailed(let why) = outcome else { return XCTFail("\(outcome)") }
        XCTAssertTrue(why.contains("the thirdparty light is running"), why)
        XCTAssertEqual(build(at: layout.installedApp), "2")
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
        XCTAssertEqual(
            UpdateHealth.judge(pending: pending, report: report, now: armed.addingTimeInterval(61)),
            .unhealthy("build 2's probes did not finish within 60s")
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
            .unhealthy("build 2's menubar came up after 30s")
        )
    }

    func testTheProbesImportTheDaemonAndDryRunTheChecksApp() {
        let app = URL(fileURLWithPath: "/tmp/Fixture/Downtimer.app")
        var asked: [[String]] = []
        let result = UpdateHealth.probe(app: app, python: "/fixture/python") { executable, arguments in
            asked.append([executable] + arguments)
            return executable.hasSuffix("DowntimerChecks") ? 1 : 0
        }
        XCTAssertTrue(result.daemonImports)
        XCTAssertFalse(result.checksDryRun)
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
        XCTAssertEqual(harness.managementAsks, 1)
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
    let feed: Data
    let archive: Data
    private(set) var fetches = 0
    /// Every feed URL asked, in order, so a test can tell which layer's feed was read.
    private(set) var fetchedURLs: [URL] = []

    init(feed: Data, archive: Data) {
        self.feed = feed
        self.archive = archive
    }

    func fetch(_ url: URL) async throws -> Data {
        fetches += 1
        fetchedURLs.append(url)
        return feed
    }

    func download(_ url: URL, to destination: URL) async throws {
        try archive.write(to: destination)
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
    nonisolated static let userID: UInt32 = 501
    private(set) var offer: UpdateOffer!

    init(
        test: UpdaterTests, preferences: [String: Any], forced: Set<String> = [], busy: Bool = false,
        armFailure: String? = nil, ownerID: UInt32 = OfferHarness.userID, sealedFeedURL: String? = nil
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
            arm: { [weak self] _, from, to in
                self?.armed.append("\(from) -> \(to)")
                return armFailure
            },
            relaunch: { [weak self] installed in self?.relaunched.append(installed) },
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
            }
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
