import AppKit

/// Whether an open Downtimer window is in use, which is what an automatic restart waits for.
///
/// Only `UpdateAutoRestart` asks. A window forgotten behind other apps, or left in front on a Mac
/// nobody is at, would otherwise hold an update back for as long as it stayed open.
struct WindowUse: Equatable {
    /// How long a window goes unused before a restart stops waiting for it.
    static let unusedAfter: TimeInterval = 60 * 60

    var isOpen: Bool
    /// Downtimer is the front app.
    var isFront: Bool
    /// When a window was last shown or Downtimer last stopped being the front app, whichever is
    /// later. The showing counts by itself because macOS can refuse to bring the app forward.
    var lastUsed: Date
    /// Seconds since the last key press, click or pointer movement anywhere on this Mac.
    var sinceInput: TimeInterval

    /// In front, a window is in use until an hour passes with no input. Behind another app, it is
    /// in use until an hour after it was last in front, however busy the Mac is.
    func holdsRestart(now: Date) -> Bool {
        guard isOpen else { return false }
        if isFront { return sinceInput < Self.unusedAfter }
        return now.timeIntervalSince(lastUsed) < Self.unusedAfter
    }

    /// Needs no Input Monitoring permission: it reads when input last came, never what it was.
    static func secondsSinceInput() -> TimeInterval {
        // kCGAnyInputEventType, which CGEventType has no case for.
        guard let anyInput = CGEventType(rawValue: ~0) else { return 0 }
        return CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: anyInput)
    }
}
