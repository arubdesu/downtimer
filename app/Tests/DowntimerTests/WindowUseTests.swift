import XCTest
@testable import Downtimer

/// Which open windows an automatic restart waits for (`WindowUse`).
final class WindowUseTests: XCTestCase {
    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    private let hour = WindowUse.unusedAfter

    private func holds(open: Bool = true, front: Bool, usedAgo: TimeInterval, inputAgo: TimeInterval) -> Bool {
        WindowUse(
            isOpen: open, isFront: front, lastUsed: now.addingTimeInterval(-usedAgo), sinceInput: inputAgo
        ).holdsRestart(now: now)
    }

    func testNoWindowNeverHoldsARestart() {
        XCTAssertFalse(holds(open: false, front: true, usedAgo: 0, inputAgo: 0))
        XCTAssertFalse(holds(open: false, front: false, usedAgo: 0, inputAgo: 0))
    }

    func testAWindowBehindOtherAppsHoldsForAnHourAfterItWasLastInFront() {
        XCTAssertTrue(holds(front: false, usedAgo: 0, inputAgo: 0))
        XCTAssertTrue(holds(front: false, usedAgo: hour - 1, inputAgo: 0))
        XCTAssertFalse(holds(front: false, usedAgo: hour, inputAgo: 0))
    }

    /// The person is at the Mac and working in another app, so input says nothing about the window.
    func testInputElsewhereDoesNotKeepAWindowBehindOtherAppsInUse() {
        XCTAssertFalse(holds(front: false, usedAgo: 5 * hour, inputAgo: 0))
    }

    /// Read for longer than an hour, and still being read.
    func testAWindowInFrontHoldsWhileSomeoneIsAtTheMac() {
        XCTAssertTrue(holds(front: true, usedAgo: 5 * hour, inputAgo: 0))
        XCTAssertTrue(holds(front: true, usedAgo: 5 * hour, inputAgo: hour - 1))
    }

    func testAWindowLeftInFrontStopsHoldingAfterAnHourWithNoInput() {
        XCTAssertFalse(holds(front: true, usedAgo: 0, inputAgo: hour))
        XCTAssertFalse(holds(front: true, usedAgo: 5 * hour, inputAgo: 5 * hour))
    }

    func testTheInputReadingIsATimeThatHasPassed() {
        let seconds = WindowUse.secondsSinceInput()
        XCTAssertGreaterThanOrEqual(seconds, 0)
        XCTAssertTrue(seconds.isFinite)
    }
}
