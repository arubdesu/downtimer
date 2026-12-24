import AppKit
import XCTest
@testable import Downtimer

/// Closing a window hands the activation policy back. Every opener promotes the app to
/// `.regular` so it can own a menu bar, and the launchd hand-off waits while it is, so a window
/// whose close does not end the session leaves a Dock icon and a copy that never hands off.
///
/// The session-ending call is injected and the close is delivered as the delegate call, so no
/// window is ordered front and `NSApp` is never reached: touching it from a test hangs the run.
@MainActor
final class WindowSessionTests: XCTestCase {
    func testClosingSettingsEndsTheWindowedSession() {
        let ended = expectation(description: "the session-ending call ran")
        let repositories = RepositoriesModel(environment: RepositoriesModel.Environment(
            defaults: LayoutPreferences(), home: "/Users/me",
            reportURL: URL(fileURLWithPath: "/nonexistent/git-repos.json"),
            configURL: URL(fileURLWithPath: "/nonexistent/config.json"), findings: { nil },
            locateDaemon: { nil }, startRecheck: { _, _, _, _ in }, log: { _ in },
            copyToPasteboard: { _ in }
        ))
        let settings = SettingsWindow(
            dependencies: LayoutFixtures.dependenciesModel(), repositories: repositories,
            endWindowedSession: { ended.fulfill() }
        )
        settings.windowWillClose(Notification(name: NSWindow.willCloseNotification))
        wait(for: [ended], timeout: 2)
    }

    func testClosingAboutEndsTheWindowedSession() {
        let ended = expectation(description: "the session-ending call ran")
        let about = AboutWindow(endWindowedSession: { ended.fulfill() })
        about.windowWillClose(Notification(name: NSWindow.willCloseNotification))
        wait(for: [ended], timeout: 2)
    }
}
