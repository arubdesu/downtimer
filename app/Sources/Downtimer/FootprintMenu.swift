import AppKit

/// The status menu's *Footprint* submenu (T8): what each light cost, read from `footprint.json`
/// in the support directory and nothing else. It changes no light.
///
/// Off by default, behind `FootprintMenuEnabled`, an app-only display preference set from
/// Settings → Setup → *Advanced*. For each light it shows the last run, the last 24 hours (the
/// kept runs that started in them) and the last 7 UTC days (the daily totals), each as network
/// received, energy, CPU seconds and peak memory, with the heaviest stage of the last run. The
/// daemon writes per-run and per-day rows only; these sums are made here when the menu opens,
/// which is decision *A light records what it cost, per light and stage, and per child only when
/// asked*. A figure the daemon did not measure is null in the file and *not measured* here, never
/// 0: git and `softwareupdate` transfer bytes nothing counts, and children's energy is measured
/// only by the measuring run.
enum FootprintMenu {
    static let preferenceKey = "FootprintMenuEnabled"
    static let defaultEnabled = false
    static let fileName = "footprint.json"
    static let schema = 1

    /// One span's figures added up. nil is not measured in any row of it.
    struct Totals: Equatable {
        var runs = 0
        var networkBytes: Double?
        /// Rows whose network figure was null, and the names of the transfers nothing counted.
        var networkUnmeasuredRuns = 0
        var networkUnmeasured: [String] = []
        var energyJoules: Double?
        /// Whether every row's children's energy was measured, or only the daemon's own.
        var childrenEnergyMeasured = true
        var cpuSeconds: Double?
        var peakBytes: Double?
    }

    static func enabled(defaults: PreferenceStore = AppIdentity.preferences) -> Bool {
        (defaults.object(forKey: preferenceKey) as? NSNumber)?.boolValue ?? defaultEnabled
    }

    /// The record, or nil when there is none or it is not the schema this reads.
    static func load(directory: URL = StatusStore.supportDirectory) -> [String: Any]? {
        let url = directory.appendingPathComponent(fileName)
        guard let data = try? Data(contentsOf: url),
              let document = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              document["schema"] as? Int == schema
        else { return nil }
        return document
    }

    private static func record(_ document: [String: Any], light: String) -> [String: Any] {
        ((document["lights"] as? [String: Any])?[light] as? [String: Any]) ?? [:]
    }

    static func runs(_ document: [String: Any], light: String) -> [[String: Any]] {
        (record(document, light: light)["runs"] as? [[String: Any]]) ?? []
    }

    static func lastRun(_ document: [String: Any], light: String) -> Totals? {
        guard let last = runs(document, light: light).last else { return nil }
        return add([last])
    }

    /// The kept runs that started within `hours` of `now`.
    static func recent(_ document: [String: Any], light: String, hours: Double, now: Date)
        -> Totals {
        let since = stamp(now.addingTimeInterval(-hours * 3600))
        return add(runs(document, light: light).filter {
            ($0["started_utc"] as? String ?? "") >= since
        })
    }

    /// The daily totals of the last `days` UTC days, today included.
    static func days(_ document: [String: Any], light: String, days: Int, now: Date) -> Totals {
        let first = String(stamp(now.addingTimeInterval(-Double(days - 1) * 86400)).prefix(10))
        let daily = (record(document, light: light)["daily"] as? [[String: Any]]) ?? []
        return add(daily.filter { ($0["date"] as? String ?? "") >= first })
    }

    static func heaviestStage(_ document: [String: Any], light: String) -> String {
        runs(document, light: light).last?["heaviest_stage"] as? String ?? ""
    }

    /// Rows added up: a run row, or a day row with `runs` and `not_measured` counts.
    static func add(_ rows: [[String: Any]]) -> Totals {
        var totals = Totals()
        for row in rows {
            let count = row["runs"] as? Int ?? 1
            totals.runs += count
            let unmeasured = row["not_measured"] as? [String: Int] ?? [:]
            if let bytes = number(row["network_bytes"]) {
                totals.networkBytes = (totals.networkBytes ?? 0) + bytes
                // A day can be partly measured: its known runs summed, the rest counted here.
                totals.networkUnmeasuredRuns += unmeasured["network_bytes"] ?? 0
            } else {
                totals.networkUnmeasuredRuns += unmeasured["network_bytes"] ?? count
            }
            for name in (row["network_unmeasured"] as? [String: Any] ?? [:]).keys.sorted()
            where !totals.networkUnmeasured.contains(name) {
                totals.networkUnmeasured.append(name)
            }
            if let daemon = number(row["energy_joules_daemon"]) {
                totals.energyJoules = (totals.energyJoules ?? 0) + daemon
            }
            if let children = number(row["energy_joules_children"]) {
                totals.energyJoules = (totals.energyJoules ?? 0) + children
            }
            if number(row["energy_joules_children"]) == nil
                || (unmeasured["energy_joules_children"] ?? 0) > 0 {
                totals.childrenEnergyMeasured = false
            }
            for field in ["cpu_seconds_daemon", "cpu_seconds_children"] {
                if let seconds = number(row[field]) {
                    totals.cpuSeconds = (totals.cpuSeconds ?? 0) + seconds
                }
            }
            for field in ["peak_memory_bytes_daemon", "peak_memory_bytes_child"] {
                if let peak = number(row[field]) {
                    totals.peakBytes = max(totals.peakBytes ?? 0, peak)
                }
            }
        }
        return totals
    }

    private static func number(_ value: Any?) -> Double? {
        guard let value, !(value is NSNull) else { return nil }
        return (value as? NSNumber)?.doubleValue
    }

    static func stamp(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        formatter.timeZone = TimeZone(identifier: "UTC")
        return formatter.string(from: date)
    }

    /// `24 hours: 1.2 MB down (git not measured), 3.4 J (downtimer only), 12.3 s CPU, 340 MB
    /// peak`, or that nothing was recorded in the span.
    static func line(_ span: String, _ totals: Totals?) -> String {
        guard let totals, totals.runs > 0 else { return "\(span): no runs recorded" }
        return "\(span): " + [
            network(totals), energy(totals),
            totals.cpuSeconds.map { String(format: "%.1f s CPU", $0) } ?? "CPU not measured",
            totals.peakBytes.map { "\(megabytes($0)) peak" } ?? "peak memory not measured",
        ].joined(separator: ", ")
    }

    private static func network(_ totals: Totals) -> String {
        guard let bytes = totals.networkBytes else {
            let names = totals.networkUnmeasured.joined(separator: ", ")
            return names.isEmpty ? "network not measured" : "network not measured (\(names))"
        }
        var parts = "\(megabytes(bytes)) down"
        if !totals.networkUnmeasured.isEmpty {
            parts += " (\(totals.networkUnmeasured.joined(separator: ", ")) not measured)"
        } else if totals.networkUnmeasuredRuns > 0 {
            let count = totals.networkUnmeasuredRuns
            parts += " (not measured in \(count == 1 ? "1 run" : "\(count) runs"))"
        }
        return parts
    }

    private static func energy(_ totals: Totals) -> String {
        guard let joules = totals.energyJoules else { return "energy not measured" }
        let figure = String(format: "%.1f J", joules)
        return totals.childrenEnergyMeasured ? figure : figure + " (downtimer only)"
    }

    static func megabytes(_ bytes: Double) -> String {
        String(format: "%.1f MB", bytes / 1_048_576)
    }

    // MARK: - Before the first record

    /// When a light's first footprint comes, said in place of its figures until it does. A
    /// footprint is recorded when a light's check finishes, so this is when its next check runs.
    enum FirstRecording: Equatable {
        /// MacAdmins Python is not where the daemon looks: no check runs at all.
        case noInterpreter
        /// The next scheduled check starts by this time: its last check, plus the longest gap in
        /// its agent's schedule, plus the agent's `--splay` window.
        case nextCheck(Date)
        /// Nothing says when: no check has finished, or the estimate has passed (the Mac slept).
        case afterFirstCheck
        /// The light's check is running now, and it has no record yet.
        case running
    }

    /// A light's LaunchAgent schedule, from the plist the bundle registers.
    struct Schedule: Equatable {
        let interval: TimeInterval
        let splay: TimeInterval
    }

    /// The light's agent plist inside the bundle, `Contents/Library/LaunchAgents`.
    static func agentPlist(light: String, bundle: Bundle = .main) -> URL {
        bundle.bundleURL.appendingPathComponent(
            "Contents/Library/LaunchAgents/com.github.arubdesu.downtimer.\(light).plist"
        )
    }

    /// The longest gap between two `StartCalendarInterval` times and the argument after `--splay`,
    /// or nil when the plist is not there or lacks either, as in an unbundled `swift run`.
    static func schedule(plist url: URL) -> Schedule? {
        guard let plist = NSDictionary(contentsOf: url) as? [String: Any],
              let times = plist["StartCalendarInterval"] as? [[String: Int]],
              let interval = longestGap(times),
              let arguments = plist["ProgramArguments"] as? [String],
              let flag = arguments.firstIndex(of: "--splay"), flag + 1 < arguments.count,
              let splay = Int(arguments[flag + 1])
        else { return nil }
        return Schedule(interval: interval, splay: TimeInterval(splay))
    }

    /// Times with an hour repeat daily, and times with only a minute repeat hourly. A plist that
    /// mixes the two, or names a day, is not one of ours and has no answer here.
    static func longestGap(_ times: [[String: Int]]) -> TimeInterval? {
        let hourly = times.allSatisfy { Set($0.keys) == ["Minute"] }
        let daily = times.allSatisfy { Set($0.keys) == ["Hour", "Minute"] }
        guard !times.isEmpty, hourly || daily else { return nil }
        let period = hourly ? 60 : 24 * 60
        let minutes = times.map { ($0["Hour"] ?? 0) * 60 + ($0["Minute"] ?? 0) }.sorted()
        // The last gap runs over the end of the hour or the day to the first time in the next.
        let following = minutes.dropFirst() + [minutes[0] + period]
        return zip(minutes, following).map { $1 - $0 }.max().map { TimeInterval($0 * 60) }
    }

    /// The light's next record. The next time in the schedule is at most `interval` after the
    /// last finish, and the run then waits up to `splay`: so it starts no later than the last
    /// finish plus both. Past that, nothing says when.
    static func firstRecording(
        interpreterMissing: Bool, checked: Date?, schedule: Schedule?, now: Date,
        running: Bool = false
    ) -> FirstRecording {
        if interpreterMissing { return .noInterpreter }
        if running { return .running }
        guard let checked, let schedule else { return .afterFirstCheck }
        let latest = checked.addingTimeInterval(schedule.interval + schedule.splay)
        return latest > now ? .nextCheck(latest) : .afterFirstCheck
    }

    /// The rows that stand in for a light's figures before its first record.
    static func placeholder(
        _ first: FirstRecording, time: (Date) -> String = FootprintMenu.shortTime
    ) -> [String] {
        switch first {
        case .noInterpreter:
            return [localized("No footprint yet: no check runs until MacAdmins Python is added"),
                    localized("Open Setup… below says where to get it")]
        case .nextCheck(let date):
            return [localized("No footprint yet: one is recorded when the next check finishes"),
                    localized("That check starts by about \(time(date))")]
        case .running:
            return [localized("No footprint yet: one is recorded when the check running now finishes")]
        case .afterFirstCheck:
            return [localized("No footprint yet: one is recorded when this light's first check finishes"),
                    localized("\(AppDelegate.runAllChecksMenuLabel) records one now")]
        }
    }

    static func shortTime(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.dateStyle = .none
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }

    /// Whether the light has any row in the record, run or day.
    static func hasRecord(_ document: [String: Any], light: String) -> Bool {
        !runs(document, light: light).isEmpty
            || !((record(document, light: light)["daily"] as? [[String: Any]]) ?? []).isEmpty
    }

    /// The rows for one light: its three spans and the heaviest stage, or, before its first
    /// record, when that comes.
    static func lines(
        _ document: [String: Any]?, light: String, now: Date,
        first: FirstRecording = .afterFirstCheck, time: (Date) -> String = FootprintMenu.shortTime
    ) -> [String] {
        guard let document, hasRecord(document, light: light) else {
            return placeholder(first, time: time)
        }
        var lines = [
            line("Last run", lastRun(document, light: light)),
            line("24 hours", recent(document, light: light, hours: 24, now: now)),
            line("7 days", days(document, light: light, days: 7, now: now)),
        ]
        let heaviest = heaviestStage(document, light: light)
        if !heaviest.isEmpty { lines.append("Heaviest stage last run: \(heaviest)") }
        return lines
    }

    /// The *Footprint* row with its submenu, one section per light in `lights` (key, label).
    /// `first` says when each light's first record comes; while MacAdmins Python is missing the
    /// submenu ends with *Open Setup…*, aimed at `setupTarget`.
    static func menuItem(
        document: [String: Any]?, lights: [(String, String)], now: Date = Date(),
        first: (String) -> FirstRecording = { _ in .afterFirstCheck },
        setupTarget: AnyObject? = nil
    ) -> NSMenuItem {
        let item = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        item.attributedTitle = Typography.menuItem(localized("Footprint"))
        let submenu = NSMenu()
        submenu.autoenablesItems = false
        for (index, (key, label)) in lights.enumerated() {
            if index > 0 { submenu.addItem(.separator()) }
            let heading = NSMenuItem(title: "", action: nil, keyEquivalent: "")
            heading.attributedTitle = Typography.menuItem(label)
            heading.isEnabled = false
            submenu.addItem(heading)
            for text in lines(document, light: key, now: now, first: first(key)) {
                let row = NSMenuItem(title: "", action: nil, keyEquivalent: "")
                row.attributedTitle = Typography.menuItem(text, secondary: true)
                row.isEnabled = false
                submenu.addItem(row)
            }
        }
        let waitsOnPython = lights.contains { key, _ in
            first(key) == .noInterpreter && !(document.map { hasRecord($0, light: key) } ?? false)
        }
        if waitsOnPython {
            submenu.addItem(.separator())
            let open = NSMenuItem(
                title: localized("Open Setup…"), action: #selector(AppDelegate.openSetup),
                keyEquivalent: ""
            )
            open.target = setupTarget
            submenu.addItem(open)
        }
        item.submenu = submenu
        return item
    }
}
