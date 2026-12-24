import AppKit

/// How long a snooze lasts, by the `--period` keys `daemon/snoozes.py` reads.
///
/// A day first and as the default: the shortest choice costs the least when somebody snoozes
/// without reading the menu, and a finding that comes back tomorrow is the valve working, not
/// failing.
enum SnoozePeriod: String, CaseIterable {
    case day = "1d"
    case week = "1w"
    case month = "1m"
    case untilEvidenceChanges = "evidence"

    static let `default` = SnoozePeriod.day

    var menuTitle: String {
        switch self {
        case .day: return "Snooze for 1 Day"
        case .week: return "Snooze for 1 Week"
        case .month: return "Snooze for 1 Month"
        case .untilEvidenceChanges: return "Snooze Until the Evidence Changes"
        }
    }
}

/// What a snooze control acts on: a finding, or one item of it, named the way the daemon finds
/// it in resolutions.json, with the snoozes already covering it.
struct SnoozeTarget: Equatable {
    let category: String
    let title: String
    let itemName: String?
    let itemPath: String?
    /// The snoozes covering it now, which *Cancel Snooze* removes. Empty when it is not snoozed.
    let snoozeIDs: [String]
    /// When the covering snooze ends, empty for one that lasts until the evidence changes.
    let untilUTC: String

    var isSnoozed: Bool { !snoozeIDs.isEmpty }

    /// The target an outline row offers: a finding or its *About* row snoozes the finding, an
    /// item row the item. Nil for everything else, which nothing can snooze.
    static func of(_ node: OutlineNode?) -> SnoozeTarget? {
        switch node {
        case .finding(let resolution):
            return SnoozeTarget(
                category: resolution.category, title: resolution.title, itemName: nil,
                itemPath: nil, snoozeIDs: resolution.snoozeIDs,
                untilUTC: resolution.snoozedUntilUTC
            )
        case .item(let entry, let parent), .entry(let entry, let parent):
            // A finding snoozed as a whole covers its items, so cancelling from one of them
            // cancels the snooze that covers it, which is the one a person sees on the row.
            let own = parent.snooze(of: entry)
            let ids = own.map { [$0.id] } ?? parent.snoozeIDs
            return SnoozeTarget(
                category: parent.category, title: parent.title, itemName: entry.name,
                itemPath: entry.path, snoozeIDs: ids,
                untilUTC: own?.untilUTC ?? parent.snoozedUntilUTC
            )
        default:
            return nil
        }
    }
}

/// What a choice in the control asks for.
enum SnoozeChoice: Equatable {
    case snooze(SnoozePeriod)
    case cancel
}

/// The words for a snooze's end, shared by the menu, the outline and the control.
enum SnoozeWording {
    /// "snoozed until Sat, Nov 21, 9:00 AM" or "snoozed until the evidence changes".
    static func snoozed(untilUTC: String, now: Date) -> String {
        guard let until = date(untilUTC) else {
            return "snoozed until the evidence changes"
        }
        return "snoozed until " + end(until, now: now)
    }

    /// The instant a `until_utc` names, or nil for a snooze that lasts until the evidence changes.
    static func date(_ untilUTC: String) -> Date? {
        untilUTC.isEmpty ? nil : ISO8601DateFormatter().date(from: untilUTC)
    }

    /// A snooze's end on this Mac's clock and in its locale: weekday, date and time ("Sat, Nov
    /// 21, 9:00 AM"), or the locale's own *Today* or *Tomorrow* with the time when the end falls
    /// on either day of `now`. Never UTC and never a duration: "in 3 hours" is stale the moment
    /// it is read, and the window is read long after it is drawn.
    ///
    /// The *Today* and *Tomorrow* words come from `DateFormatter.doesRelativeDateFormatting`,
    /// which compares against the real clock, not `now`; the end is moved by the whole days
    /// between the two first, so a test's fixed `now` gets the words its own day would.
    static func end(
        _ until: Date, now: Date, calendar: Calendar = .current, locale: Locale = .current
    ) -> String {
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = locale
        let days = calendar.dateComponents(
            [.day], from: calendar.startOfDay(for: now), to: calendar.startOfDay(for: until)
        ).day ?? -1
        guard days == 0 || days == 1 else {
            formatter.setLocalizedDateFormatFromTemplate("EEEMMMdjmm")
            return formatter.string(from: until)
        }
        let realToday = calendar.startOfDay(for: Date())
        let shift = calendar.dateComponents(
            [.day], from: calendar.startOfDay(for: now), to: realToday
        ).day ?? 0
        formatter.doesRelativeDateFormatting = true
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        let moved = calendar.date(byAdding: .day, value: shift, to: until) ?? until
        return formatter.string(from: moved)
    }

    /// The exact end for a tooltip, in full and still local: "Saturday, November 21, 2026 at
    /// 9:00:00 AM GMT+9".
    static func exactEnd(
        _ until: Date, calendar: Calendar = .current, locale: Locale = .current
    ) -> String {
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = locale
        formatter.dateStyle = .full
        formatter.timeStyle = .long
        return formatter.string(from: until)
    }

    /// Why a snooze no longer applies, for the Snoozed section's ended rows.
    static func ended(state: String) -> String? {
        switch state {
        case "expired": return "snooze ended"
        case "evidence_changed": return "snooze ended: the evidence changed"
        case "no_finding": return "snooze ended: the finding is gone"
        default: return nil
        }
    }
}

/// A pull-down button that snoozes or un-snoozes whatever `snoozeTarget` names.
///
/// Its own type, owning no window, so any pane that shows a finding can attach one: set
/// `snoozeTarget` when the selection changes and handle `onChoice`. It runs nothing itself,
/// which is what lets a test drive it and a second window reuse it with its own writer.
@MainActor
final class SnoozeControl: NSPopUpButton {
    /// Set on every selection change; nil disables the control.
    var snoozeTarget: SnoozeTarget? {
        didSet { rebuildMenu() }
    }
    var onChoice: ((SnoozeTarget, SnoozeChoice) -> Void)?

    /// The accessibility name, which is also the tooltip of an enabled control.
    static let title = "Snooze"

    init() {
        super.init(frame: .zero, pullsDown: true)
        bezelStyle = .regularSquare
        isBordered = false
        setAccessibilityLabel(Self.title)
        (cell as? NSPopUpButtonCell)?.arrowPosition = .noArrow
        rebuildMenu()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("not used")
    }

    /// The menu's titles in order, separators as "-", for a test and for VoiceOver alike.
    static func entries(for target: SnoozeTarget?, now: Date = Date()) -> [String] {
        guard let target else { return [] }
        var titles: [String] = []
        if target.isSnoozed {
            let until = SnoozeWording.snoozed(untilUTC: target.untilUTC, now: now)
            titles.append(until.capitalizedFirst)
            titles.append("Cancel Snooze")
            titles.append("-")
        }
        titles.append(contentsOf: SnoozePeriod.allCases.map(\.menuTitle))
        return titles
    }

    private func rebuildMenu() {
        let menu = NSMenu()
        menu.autoenablesItems = false
        // A pull-down draws its first item as the button face, so the face is the symbol.
        let face = NSMenuItem(title: "", action: nil, keyEquivalent: "")
        face.image = NSImage(systemSymbolName: "moon.zzz", accessibilityDescription: Self.title)
        menu.addItem(face)
        for title in Self.entries(for: snoozeTarget) {
            if title == "-" {
                menu.addItem(.separator())
                continue
            }
            let item = NSMenuItem(title: title, action: #selector(choose(_:)), keyEquivalent: "")
            item.target = self
            if title == "Cancel Snooze" {
                item.representedObject = "cancel"
            } else if let period = SnoozePeriod.allCases.first(where: { $0.menuTitle == title }) {
                item.representedObject = period.rawValue
            } else {
                // The "snoozed until …" line says what stands; it does nothing.
                item.isEnabled = false
                item.action = nil
            }
            menu.addItem(item)
        }
        self.menu = menu
        isEnabled = snoozeTarget != nil
        toolTip = snoozeTarget == nil
            ? "Select a finding or one of its items to snooze it"
            : (snoozeTarget?.isSnoozed == true ? "Snoozed; choose to change or cancel" : Self.title)
    }

    @objc private func choose(_ sender: NSMenuItem) {
        guard let target = snoozeTarget, let key = sender.representedObject as? String else {
            return
        }
        if key == "cancel" {
            onChoice?(target, .cancel)
        } else if let period = SnoozePeriod(rawValue: key) {
            onChoice?(target, .snooze(period))
        }
    }
}

/// The arguments for `daemon/snoozes.py`, which records the snooze through the daemon's atomic,
/// schema-stamped writer and applies it to both published documents under the state lock.
enum SnoozeRunner {
    static func arguments(script: String, target: SnoozeTarget, choice: SnoozeChoice) -> [String] {
        switch choice {
        case .cancel:
            return [script] + target.snoozeIDs.flatMap { ["--cancel", $0] }
        case .snooze(let period):
            var argv = [script, "--category", target.category, "--title", target.title]
            if let name = target.itemName {
                argv += ["--item-name", name, "--item-path", target.itemPath ?? ""]
            }
            return argv + ["--period", period.rawValue]
        }
    }

    /// Why a run's exit status is not success, in words for the pane's outcome line.
    static func failure(exitStatus: Int32) -> String? {
        switch exitStatus {
        case 0: return nil
        // `daemon/snoozes.py`'s EXIT_UNREADABLE and EXIT_NO_FINDING.
        case 5:
            return "snoozes.json could not be read, so nothing was snoozed and it was left as it is"
        case 6: return "that finding is no longer in the report, so there is nothing to snooze"
        default: return "the snooze was not recorded (exit \(exitStatus))"
        }
    }
}

private extension String {
    var capitalizedFirst: String { prefix(1).uppercased() + dropFirst() }
}
