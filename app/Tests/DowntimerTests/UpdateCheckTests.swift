import AppKit
import XCTest

@testable import Downtimer

/// *Check for Updates…*: the feed's notes, the look that names a build before anything is
/// downloaded, the look the menu item and the title bar share, and the window's states.
final class UpdateCheckTests: XCTestCase {
    var updater: UpdaterTests!

    override func setUpWithError() throws {
        updater = UpdaterTests()
        try updater.setUpWithError()
    }

    override func tearDownWithError() throws {
        try updater.tearDownWithError()
    }

    static let feedURL = "https://updates.example.com/index.xml"

    // MARK: - The feed's notes

    func testTheNotesAreReadFromCDATAAsPlainText() throws {
        let notes = "- The nightly build `0.2.0 (20261212.1200)`.\n- <a href=\"x\">a link</a> & more."
        let item = UpdaterTests.item(build: "2").replacingOccurrences(
            of: "<enclosure",
            with: "<description sparkle:format=\"plain-text\"><![CDATA[\(notes)]]></description>\n<enclosure"
        )
        let parsed = try UpdateFeed.parse(Data(UpdaterTests.feed(items: [item]).utf8))
        XCTAssertEqual(parsed.items.first?.notes, notes)
    }

    func testAnEscapedDescriptionReadsTheSameAndABlankOneIsNone() throws {
        let escaped = UpdaterTests.item(build: "2").replacingOccurrences(
            of: "<enclosure", with: "<description>- One &amp; two.</description>\n<enclosure"
        )
        let blank = UpdaterTests.item(build: "3").replacingOccurrences(
            of: "<enclosure", with: "<description>  \n </description>\n<enclosure"
        )
        let items = try UpdateFeed.parse(Data(UpdaterTests.feed(items: [escaped, blank]).utf8)).items
        XCTAssertEqual(items.map(\.notes), ["- One & two.", nil])
    }

    /// The committed fixture has no description, as every feed before notes: it still parses.
    func testAnItemWithNoDescriptionHasNoNotes() throws {
        let data = try Data(contentsOf: UpdaterTests.fixtures.appendingPathComponent("update-feed.xml"))
        let parsed = try UpdateFeed.parse(data)
        XCTAssertEqual(parsed.items.count, 1)
        XCTAssertNil(parsed.items.first?.notes)
    }

    func testLongNotesAreCut() {
        let long = String(repeating: "a", count: UpdateFeed.maximumNotesCharacters + 10)
        let cut = UpdateFeed.notes(long)
        XCTAssertEqual(cut?.count, UpdateFeed.maximumNotesCharacters)
        XCTAssertEqual(cut?.last, "…")
    }

    // MARK: - The look asked for

    /// The look names the build and downloads nothing; *Install* stages it; a look after that
    /// names it as downloaded.
    @MainActor
    func testTheAskedLookNamesTheBuildAndOnlyInstallDownloadsIt() async throws {
        let harness = try OfferHarness(
            test: updater, preferences: [UpdatePreferences.feedURLKey: Self.feedURL]
        )
        let answer = await harness.offer.lookAskedFor()
        guard case .newer(let item, let staged) = answer else { return XCTFail("\(answer)") }
        XCTAssertEqual(item.build, "20261212.1200")
        XCTAssertFalse(staged)
        XCTAssertEqual(harness.transport.downloads, 0, "nothing downloads before Install")
        XCTAssertFalse(harness.offer.isStaged)
        XCTAssertEqual(harness.offer.note, "available: build 20261212.1200 (0.2.0), not downloaded")
        let installed = await harness.offer.installAsked()
        guard case .staged(let record) = installed else { return XCTFail("\(installed)") }
        XCTAssertEqual(record.build, "20261212.1200")
        XCTAssertEqual(harness.transport.downloads, 1)
        XCTAssertTrue(harness.offer.isStaged)
        let again = await harness.offer.lookAskedFor()
        XCTAssertEqual(again, .newer(item, staged: true))
        XCTAssertEqual(harness.transport.downloads, 1)
    }

    @MainActor
    func testAFeedWithNothingNewerSaysSo() async throws {
        let harness = try OfferHarness(
            test: updater, preferences: [UpdatePreferences.feedURLKey: Self.feedURL]
        )
        harness.transport.feed = Data(UpdaterTests.feed(items: [UpdaterTests.item(build: "20261101.0000")]).utf8)
        let answer = await harness.offer.lookAskedFor()
        XCTAssertEqual(answer, .newest("no newer build"))
    }

    @MainActor
    func testTurnedOffAndNoFeedSayWhyAndFetchNothing() async throws {
        let disabled = try OfferHarness(test: updater, preferences: [
            UpdatePreferences.feedURLKey: Self.feedURL, UpdatePreferences.disabledKey: true,
        ])
        let off = await disabled.offer.lookAskedFor()
        XCTAssertEqual(off, .off("turned off"))
        XCTAssertEqual(disabled.transport.fetches, 0)
        let unset = try OfferHarness(test: updater, preferences: [:])
        let noFeed = await unset.offer.lookAskedFor()
        XCTAssertEqual(noFeed, .off("no UpdateFeedURL is set"))
        XCTAssertEqual(unset.transport.fetches, 0)
    }

    /// A root-owned copy on a managed Mac: the updater refuses it, with `ownershipRefusal`'s text.
    @MainActor
    func testARootOwnedCopyTheUpdaterRefusesSaysWhy() async throws {
        let harness = try OfferHarness(
            test: updater, preferences: [UpdatePreferences.feedURLKey: Self.feedURL], ownerID: 0
        )
        harness.management = .managed("it is enrolled in MDM")
        let answer = await harness.offer.lookAskedFor()
        XCTAssertEqual(
            answer,
            .off("this copy is owned by root and this Mac is managed: it is enrolled in MDM")
        )
        XCTAssertEqual(harness.transport.fetches, 0)
    }

    /// The menu item and the title bar's button asking at once share one look and its answer.
    @MainActor
    func testTwoAsksShareOneLook() async throws {
        let harness = try OfferHarness(
            test: updater, preferences: [UpdatePreferences.feedURLKey: Self.feedURL]
        )
        let offer = try XCTUnwrap(harness.offer)
        let gate = FetchGate()
        harness.transport.beforeFetch = { await gate.wait() }
        let menu = Task { @MainActor in await offer.lookAskedFor() }
        while !offer.isChecking { await Task.yield() }
        let titlebar = Task { @MainActor in await offer.lookAskedFor() }
        for _ in 0..<20 { await Task.yield() }
        await gate.open()
        let first = await menu.value
        let second = await titlebar.value
        XCTAssertEqual(first, second)
        XCTAssertEqual(harness.transport.fetches, 1, "one look, not two")
    }

    /// A scheduled look running when the window asks ends first; the asked look runs after it
    /// and names the build that look staged.
    @MainActor
    func testAnAskDuringAScheduledLookWaitsForIt() async throws {
        let harness = try OfferHarness(
            test: updater, preferences: [UpdatePreferences.feedURLKey: Self.feedURL]
        )
        let offer = try XCTUnwrap(harness.offer)
        let gate = FetchGate()
        harness.transport.beforeFetch = { await gate.wait() }
        let scheduled = Task { @MainActor in await offer.check() }
        while !offer.isChecking { await Task.yield() }
        let asked = Task { @MainActor in await offer.lookAskedFor() }
        await gate.open()
        await scheduled.value
        let answer = await asked.value
        guard case .newer(_, let staged) = answer else { return XCTFail("\(answer)") }
        XCTAssertTrue(staged)
        XCTAssertEqual(harness.transport.fetches, 2)
        XCTAssertEqual(harness.transport.downloads, 1)
    }

    // MARK: - The window's states

    static let running = BuildIdentity(info: [
        "CFBundleShortVersionString": "0.1.0", "CFBundleVersion": "20261227.1320",
    ])

    static func feedItem(notes: String? = "- A fix.") -> UpdateFeedItem {
        UpdateFeedItem(
            title: "Downtimer 0.1.1", build: "20261228.0900", shortVersion: "0.1.1",
            minimumSystemVersion: "13.0", url: URL(string: "https://updates.example.com/a.zip")!,
            length: 10, edSignature: "c2ln", notes: notes
        )
    }

    @MainActor
    func model(
        look: UpdateLookAnswer, install: UpdateLookAnswer = .failed("unused"),
        restart: @escaping @MainActor () -> UpdateRestartAnswer = { .restarting },
        waitingFor: @escaping @MainActor () -> UpdateWait = { UpdateWait(running: [], progress: nil) }
    ) -> UpdateCheckModel {
        UpdateCheckModel(
            running: Self.running, look: { look }, install: { install }, restart: restart,
            waitingFor: waitingFor
        )
    }

    @MainActor
    func testANewerBuildIsNamedWithItsDateAndNotesAndInstallOffersTheRestart() async {
        let item = Self.feedItem()
        let record = StagedRecord(build: item.build, shortVersion: "0.1.1", stagedUTC: "x")
        let model = model(look: .newer(item, staged: false), install: .staged(record))
        var closed = false
        model.close = { closed = true }
        await model.look()
        XCTAssertEqual(model.headline, "Downtimer 0.1.1 (20261228.0900) is available")
        let utc = TimeZone(identifier: "UTC")!
        let detail = model.detail(locale: Locale(identifier: "en_US"), timeZone: utc)
        XCTAssertEqual(
            detail?.replacingOccurrences(of: "\u{202F}", with: " "),
            "Built Dec 28, 2026 at 9:00 AM. You have 0.1.0 (20261227.1320)."
        )
        XCTAssertEqual(model.notes, "- A fix.")
        XCTAssertEqual(model.primaryTitle, "Install")
        XCTAssertEqual(model.secondaryTitle, "Not Now")
        await model.primary()
        XCTAssertEqual(model.state, .ready(version: "0.1.1", build: "20261228.0900"))
        XCTAssertEqual(model.headline, "Downtimer 0.1.1 (20261228.0900) is ready to install")
        XCTAssertEqual(model.primaryTitle, "Restart to Update")
        XCTAssertNil(model.notes)
        XCTAssertFalse(closed)
    }

    @MainActor
    func testABuildAlreadyDownloadedOffersTheRestartAndARefusedRestartSaysWhy() async {
        let model = model(
            look: .newer(Self.feedItem(notes: nil), staged: true),
            restart: { .failed("restart failed: nothing is staged") }
        )
        await model.look()
        XCTAssertEqual(model.primaryTitle, "Restart to Update")
        XCTAssertNil(model.notes, "a feed with no notes shows none")
        XCTAssertTrue(model.detail()?.hasSuffix("It is downloaded and checked.") ?? false)
        await model.primary()
        XCTAssertEqual(model.state, .failed("restart failed: nothing is staged"))
        XCTAssertEqual(model.headline, "The update did not finish")
    }

    @MainActor
    func testARestartWaitsForARunningCheckAndThenHappensByItself() async {
        var asks = 0
        var answer = UpdateRestartAnswer.waits
        var wait = UpdateWait(running: ["Third-party apps"], progress: "15 of 16 upstream versions")
        let model = model(
            look: .newer(Self.feedItem(), staged: true),
            restart: { asks += 1; return answer }, waitingFor: { wait }
        )
        await model.look()
        await model.primary()
        XCTAssertEqual(model.headline, "Waiting for a check to finish")
        XCTAssertEqual(
            model.detail(),
            "Checking Third-party apps. 15 of 16 upstream versions done. "
                + "Downtimer restarts by itself when it finishes."
        )
        XCTAssertNil(model.primaryTitle)
        XCTAssertEqual(model.secondaryTitle, "Cancel")
        // While the light runs, a look shows its progress without asking again.
        wait = UpdateWait(running: ["Third-party apps"], progress: "16 of 16 upstream versions")
        XCTAssertFalse(model.pollWait())
        XCTAssertEqual(model.state, .waiting(wait))
        XCTAssertEqual(asks, 1)
        // A look asked for meanwhile, or a second click, leaves the wait alone.
        await model.look()
        model.restart()
        XCTAssertEqual(model.state, .waiting(wait))
        XCTAssertEqual(asks, 1)
        // The check ended.
        wait = UpdateWait(running: [], progress: nil)
        answer = .restarting
        XCTAssertTrue(model.pollWait())
        XCTAssertEqual(asks, 2)
        model.stopWaiting()
    }

    @MainActor
    func testAPidThatOutlivesItsCheckOnlyDelaysTheRestart() {
        var asks = 0
        let model = model(
            look: .newest("unused"), restart: { asks += 1; return asks == 1 ? .waits : .restarting },
            waitingFor: { UpdateWait(running: ["Git repos"], progress: nil) }
        )
        model.restart()
        for _ in 1..<UpdateCheckModel.waitPollsBetweenAsks { XCTAssertFalse(model.pollWait()) }
        XCTAssertEqual(asks, 1)
        XCTAssertTrue(model.pollWait())
        XCTAssertEqual(asks, 2)
        model.stopWaiting()
    }

    @MainActor
    func testClosingTheWindowEndsTheWait() {
        var asks = 0
        let model = model(look: .newest("unused"), restart: { asks += 1; return .waits })
        model.restart()
        XCTAssertEqual(model.detail(), "A check is running. Downtimer restarts by itself when it finishes.")
        model.stopWaiting()
        XCTAssertTrue(model.pollWait(), "a wait that ended asks for nothing")
        XCTAssertEqual(asks, 1)
    }

    func testTheWaitNamesTheLightWhoseProcessIsAlive() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let labels = ["git": "Git repos", "apple": "Apple / OS updates"]
        XCTAssertEqual(UpdateWait.now(labels: labels, directory: directory).running, [])
        try Data("{\"pid\": \(getpid())}".utf8).write(to: RunLock.url(light: "git", directory: directory))
        // No process has the largest pid_t.
        try Data("{\"pid\": \(Int32.max)}".utf8).write(to: RunLock.url(light: "apple", directory: directory))
        XCTAssertEqual(UpdateWait.now(labels: labels, directory: directory).running, ["Git repos"])
    }

    @MainActor
    func testNothingNewerNamesTheRunningBuild() async {
        let model = model(look: .newest("no newer build"))
        var closed = false
        model.close = { closed = true }
        await model.look()
        XCTAssertEqual(model.headline, "Downtimer 0.1.0 (20261227.1320) is the newest build")
        XCTAssertNil(model.detail())
        XCTAssertEqual(model.primaryTitle, "OK")
        XCTAssertNil(model.secondaryTitle)
        await model.primary()
        XCTAssertTrue(closed)
        let needs = self.model(look: .newest("build 20270101.0900 needs macOS 27.0"))
        await needs.look()
        XCTAssertEqual(needs.detail(), "build 20270101.0900 needs macOS 27.0")
    }

    @MainActor
    func testTurnedOffAndRefusedShowTheUpdatersReason() async {
        for reason in [
            "turned off by a configuration profile", "no UpdateFeedURL is set",
            "this copy is owned by root and this Mac is managed: it is enrolled in MDM",
        ] {
            let model = model(look: .off(reason))
            await model.look()
            XCTAssertEqual(model.headline, "Downtimer does not look for updates here")
            XCTAssertEqual(model.detail(), reason)
            XCTAssertEqual(model.primaryTitle, "OK")
        }
        let failed = model(look: .failed("feed: offline"))
        await failed.look()
        XCTAssertEqual(failed.detail(), "feed: offline")
    }

    @MainActor
    func testWhileALookRunsOnlyCloseIsOffered() {
        let model = model(look: .newest("no newer build"))
        XCTAssertEqual(model.state, .looking)
        XCTAssertEqual(model.headline, "Checking for updates…")
        XCTAssertNil(model.primaryTitle)
        XCTAssertEqual(model.secondaryTitle, "Close")
    }

    // MARK: - The menu

    /// Held: `NSMenuItem.target` is weak.
    private let target = NSObject()

    @MainActor
    func testTheApplicationMenuHasCheckForUpdatesAfterAbout() throws {
        let items = MainMenu.applicationMenuItem(settingsTarget: target, quitTarget: target)
            .submenu?.items ?? []
        let titles = items.map(\.title)
        let about = try XCTUnwrap(titles.firstIndex(of: "About Downtimer"), "\(titles)")
        let check = items[about + 1]
        XCTAssertEqual(check.title, "Check for Updates…")
        XCTAssertEqual(check.action, #selector(AppDelegate.checkForUpdates))
        XCTAssertNotNil(check.target, "an untargeted item is a grayed-out item")
    }
}
