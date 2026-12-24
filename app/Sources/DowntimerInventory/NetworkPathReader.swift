import Foundation
import Network

/// The current network path as Network.framework reports it, for the daemon's download gate.
///
/// `expensive` is cellular or a personal hotspot, `constrained` is Low Data Mode. The daemon
/// treats either as one low data signal, as Munki 7.4 does (munki/munki#1371, by Graham Gilbert,
/// Apache License 2.0; the approach only, no code copied), and keeps both so its log can say
/// which was set. `timedOut` with both flags nil is a monitor that reported no path in time,
/// which the daemon reads as unknown, never as "not low data".
///
/// `lowPower` is `ProcessInfo.isLowPowerModeEnabled`, read beside the path (T8) so one helper
/// run answers both of the download gate's conditions. It is read whether or not the monitor
/// answered; nil means it was not read, which the daemon treats as unknown and postpones nothing.
struct NetworkPathAnswer: Encodable, Equatable {
    let status: String
    let expensive: Bool?
    let constrained: Bool?
    let interfaces: [String]
    let timedOut: Bool
    var lowPower: Bool? = nil

    enum CodingKeys: String, CodingKey {
        case status
        case expensive
        case constrained
        case interfaces
        case timedOut = "timed_out"
        case lowPower = "low_power"
    }

    /// Encoded with `null` for an unmeasured flag rather than leaving the key out, so the
    /// daemon's reader sees the field it checks and finds no boolean in it.
    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(status, forKey: .status)
        try container.encode(expensive, forKey: .expensive)
        try container.encode(constrained, forKey: .constrained)
        try container.encode(interfaces, forKey: .interfaces)
        try container.encode(timedOut, forKey: .timedOut)
        try container.encode(lowPower, forKey: .lowPower)
    }

    /// The same answer with Low Power Mode as `processInfo` reports it.
    func withLowPower(_ processInfo: ProcessInfo = .processInfo) -> NetworkPathAnswer {
        var answer = self
        answer.lowPower = processInfo.isLowPowerModeEnabled
        return answer
    }

    static let noAnswer = NetworkPathAnswer(
        status: "unknown", expensive: nil, constrained: nil, interfaces: [], timedOut: true
    )
}

enum NetworkPathReader {
    /// How long to wait for the monitor's first path, Munki's figure.
    static let waitSeconds: Double = 5

    /// The first path a one-shot `NWPathMonitor` reports, or `noAnswer` after `waitSeconds`.
    ///
    /// The monitor answers on its own queue; a semaphore makes that synchronous, because the
    /// helper prints one document and exits.
    static func current(waitSeconds: Double = waitSeconds) -> NetworkPathAnswer {
        let monitor = NWPathMonitor()
        let queue = DispatchQueue(label: "downtimer.network-path")
        let reported = DispatchSemaphore(value: 0)
        let lock = NSLock()
        var answer: NetworkPathAnswer?
        monitor.pathUpdateHandler = { path in
            lock.lock()
            if answer == nil { answer = describe(path) }
            lock.unlock()
            reported.signal()
        }
        monitor.start(queue: queue)
        let outcome = reported.wait(timeout: .now() + waitSeconds)
        monitor.cancel()
        lock.lock()
        defer { lock.unlock() }
        guard outcome == .success, let answer else { return .noAnswer }
        return answer
    }

    static func describe(_ path: NWPath) -> NetworkPathAnswer {
        NetworkPathAnswer(
            status: statusName(path.status),
            expensive: path.isExpensive,
            constrained: path.isConstrained,
            interfaces: path.availableInterfaces.map { "\($0.name):\(typeName($0.type))" },
            timedOut: false
        )
    }

    static func statusName(_ status: NWPath.Status) -> String {
        switch status {
        case .satisfied: return "satisfied"
        case .unsatisfied: return "unsatisfied"
        case .requiresConnection: return "requires_connection"
        @unknown default: return "unknown"
        }
    }

    static func typeName(_ type: NWInterface.InterfaceType) -> String {
        switch type {
        case .wifi: return "wifi"
        case .cellular: return "cellular"
        case .wiredEthernet: return "wired"
        case .loopback: return "loopback"
        case .other: return "other"
        @unknown default: return "unknown"
        }
    }

    /// The document the daemon reads, one line of sorted-key JSON.
    static func encoded(_ answer: NetworkPathAnswer) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return try encoder.encode(answer)
    }
}
