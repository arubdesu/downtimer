import Foundation

/// How far along a running check is, read from the `progress-<light>.json` the daemon writes
/// while it works.
///
/// The menubar's only signal during a run is a pulsing square, which says *something is
/// happening* and nothing about how much is left. Light 3 spends most of a long run inside two
/// loops — one `autopkg run --check` per uncached tool, then one per ready recipe — and from
/// outside, ninety seconds of that is indistinguishable from a hang.
///
/// Never evidence. No verdict is read from this, a missing file changes no answer, and the
/// daemon deletes it when the light lands.
struct CheckProgress: Decodable {
    let light: String
    let stage: String
    let done: Int
    let total: Int
    /// Stamped by `artifacts.publish` on every write, and the only way to tell a stage that is
    /// working slowly from a process that was killed holding the file open.
    let generatedUTC: String

    enum CodingKeys: String, CodingKey {
        case light
        case stage
        case done
        case total
        case generatedUTC = "generated_utc"
    }

    /// Matches `progress.FRESH_SECONDS` on the daemon side. Generous against the slowest single
    /// item measured: one `autopkg run --check` against a cold cache.
    static let freshnessThreshold: TimeInterval = 180

    /// What the menu row says, or nil when there is nothing worth adding.
    ///
    /// A total of zero is a stage with no work in it, which reads as a stall rather than as
    /// progress, so it is dropped. Counted from the first completion, so the row says *1 of 18*
    /// once one is done rather than claiming a finished item before any has finished.
    var note: String? {
        guard total > 0 else { return nil }
        return "\(done) of \(total) \(stage)"
    }

    static func load(light: String, directory: URL = StatusStore.supportDirectory) -> CheckProgress? {
        let url = directory.appendingPathComponent("progress-\(light).json")
        guard let data = try? Data(contentsOf: url) else { return nil }
        guard let progress = try? JSONDecoder().decode(CheckProgress.self, from: data) else {
            return nil
        }
        return progress.isFresh ? progress : nil
    }

    var isFresh: Bool {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        guard let written = formatter.date(from: generatedUTC) else { return false }
        return Date().timeIntervalSince(written) <= Self.freshnessThreshold
    }
}

/// A light's run lock, `run-<light>.lock` beside status.json, as far as the app reads it.
///
/// The daemon holds it with `flock` for as long as a light runs and publishes, and writes its pid
/// and start inside for the message a second run logs. The lock itself is never taken to read it:
/// a probe that took it, however briefly, could make a scheduled run starting in that instant find
/// its light busy and do nothing. The one exception is the updater's swap, `UpdateRunLocks`, which
/// accepts that cost for the milliseconds a swap takes.
enum RunLock {
    static func url(light: String, directory: URL = StatusStore.supportDirectory) -> URL {
        return directory.appendingPathComponent("run-\(light).lock")
    }

    /// The holder's pid, or nil when the file names none - empty mid-write, or unreadable.
    static func holderPID(from data: Data) -> pid_t? {
        guard let object = try? JSONSerialization.jsonObject(with: data),
            let written = object as? [String: Any],
            let pid = written["pid"] as? Int, pid > 0, pid <= Int(Int32.max)
        else { return nil }
        return pid_t(pid)
    }
}
