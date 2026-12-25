import XCTest

@testable import Downtimer

/// A pending mark is the daemon's own between its status write and its report. It is said only
/// once the daemon no longer holds the state lock, which is a run that stopped there.
final class ReportNotRefreshedTests: XCTestCase {
    private func mark(pending: Bool?) throws -> ReportNotRefreshed {
        var fields = "\"error\": \"e\", \"report_generated_utc\": \"2026-12-01T00:00:00Z\""
        if let pending { fields += ", \"pending\": \(pending)" }
        return try JSONDecoder().decode(ReportNotRefreshed.self, from: Data("{\(fields)}".utf8))
    }

    func testAPendingMarkIsNotSaidWhileTheLockIsHeld() throws {
        XCTAssertFalse(try mark(pending: true).isShown(stateLockHeld: true))
        XCTAssertTrue(try mark(pending: true).isShown(stateLockHeld: false))
    }

    func testAFailedReportIsSaidWhateverTheLock() throws {
        XCTAssertTrue(try mark(pending: nil).isShown(stateLockHeld: true))
        XCTAssertTrue(try mark(pending: false).isShown(stateLockHeld: true))
    }

    func testTheProbeSeesALockAnotherDescriptorHolds() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("dt-state-lock-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: directory) }
        let lockPath = directory.appendingPathComponent("status.json.lock").path
        XCTAssertFalse(StateLock.isHeld(lockPath: lockPath), "no lock file is no holder")
        let holder = open(lockPath, O_CREAT | O_RDWR, 0o600)
        XCTAssertGreaterThanOrEqual(holder, 0)
        defer { close(holder) }
        XCTAssertFalse(StateLock.isHeld(lockPath: lockPath))
        XCTAssertEqual(flock(holder, LOCK_EX), 0)
        XCTAssertTrue(StateLock.isHeld(lockPath: lockPath))
        flock(holder, LOCK_UN)
        XCTAssertFalse(StateLock.isHeld(lockPath: lockPath))
    }
}
