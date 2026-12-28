import AppKit
import SwiftUI

/// The Side Quests window's state: the wheel built from the report and the ranking, the spin, and
/// which thing and entry the detail panel shows. Everything outside the process is injected, so a
/// test builds it from fixtures and never reads the support directory or touches `NSApp`.
@MainActor
final class SideQuestsModel: ObservableObject {
    struct Environment {
        /// The bytes of `resolutions.json`; nil when there is none to read.
        var readReport: () -> Data? = { try? Data(contentsOf: ResolutionReport.url) }
        var loadRanking: () -> ResolutionRanking? = { ResolutionRanking.bundled() }
        /// The lights switched off, whose findings stay off the wheel. Empty by default so a test
        /// never reads the preference domain; `SideQuestsWindow` reads `AppConfig`.
        var lightsOff: () -> Set<String> = { [] }
        /// A number in 0..<1 per spin; injected so a test decides where the wheel lands.
        var roll: () -> Double = { Double.random(in: 0..<1) }
        /// Read at each spin, as the menubar flourish reads it at each start.
        var reduceMotion: () -> Bool = {
            NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        }
        var now: () -> Date = Date.init
        /// Ends a spin after its duration. Injected so a test can finish it at once or never.
        var after: (TimeInterval, @escaping @MainActor () -> Void) -> Void = { delay, work in
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
                Task { @MainActor in work() }
            }
        }
        /// The command, and whether it has a credential in it (`CopiedCommand.write`).
        var copyToPasteboard: (String, Bool) -> Void = { command, withCredential in
            CopiedCommand.write(command, withCredential: withCredential, to: NSPasteboard.general)
        }
        /// Where *Copy Command* reads a credential its command's placeholder stands for.
        var mirrorCredentials: MirrorCredentialStore = KeychainMirrorCredential()
        var openURL: (URL) -> Void = { NSWorkspace.shared.open($0) }
        var revealInFinder: (String) -> Void = { path in
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
        }
        var walkthroughDocument: () -> String? = { Walkthrough.bundledDocument() }
        /// Snoozes every entry of the landed thing for a day, then calls back with why it did not,
        /// or nil. Nil draws no *Snooze* button: a test, or a window built without the daemon.
        /// `SideQuestsWindow` sets it to `SideQuestSnooze.run`.
        var snooze: ((SideQuestThing, @escaping @MainActor (String?) -> Void) -> Void)?
    }

    enum Load: Equatable {
        case unreadable
        case empty
        case ready
    }

    private let environment: Environment
    @Published private(set) var load = Load.empty
    @Published private(set) var slots: [WheelSlot] = []
    /// Whether the ranking was in the bundle; false means every thing weighs the same.
    @Published private(set) var weighted = false
    /// The slot the wheel rests on, or nil before the first spin and on an empty wheel.
    @Published private(set) var landed: Int?
    /// The entry of the landed thing the panel shows, as a row of the outline is selected.
    @Published var selectedEntry = 0
    /// The spin in progress and when it started; nil at rest.
    @Published private(set) var spin: (motion: WheelSpin, started: Date)?
    /// Where the reel rests, in rows; the view adds the spin's progress on top.
    @Published private(set) var restingPosition: Double = 0
    @Published private(set) var copied = false
    /// Why the last *Copy Command* copied nothing, "" when it did.
    @Published private(set) var copyRefusal = ""
    /// Whether *More* is open in the panel, kept across landings as the Resolutions pane keeps it
    /// across selections.
    @Published var moreExpanded = false
    /// Why the last snooze was not recorded, until the next spin; empty when it was.
    @Published private(set) var snoozeNote = ""
    @Published private(set) var snoozing = false
    private var spinToken = 0
    /// Lazily, once: the tasks document is read only when an (i) is first asked about.
    private lazy var walkthroughs: String? = environment.walkthroughDocument()

    init(environment: Environment = Environment()) {
        self.environment = environment
    }

    var landedThing: SideQuestThing? { landed.map { slots[$0].thing } }

    var landedEntry: SideQuestEntry? {
        guard let thing = landedThing, thing.entries.indices.contains(selectedEntry) else {
            return nil
        }
        return thing.entries[selectedEntry]
    }

    var isSpinning: Bool { spin != nil }

    /// The line above the wheel: what is on it and why, or why nothing is.
    var headerText: String {
        switch load {
        case .unreadable:
            return "resolutions.json could not be read, so nothing is on the wheel. This window "
                + "reads it again when the daemon next writes it."
        case .empty:
            return "No side quests: nothing optional to do, and nothing that needs expert "
                + "knowledge. The Resolutions window lists what the lights are failing for."
        case .ready:
            let count = slots.count
            let ranking = weighted
                ? localized("The easiest and most worth doing come up most often.")
                : localized("The ranking is not in this build, so every thing is equally likely.")
            return localized("""
                \(count) things on the wheel: work no light waits on, and work that needs \
                expert knowledge. Respin as often as you like.
                """) + " " + ranking
        }
    }

    /// Reads the report and ranking again and rebuilds the wheel, keeping the landed thing when it
    /// is still there: a daemon write while somebody reads a command must not move the command.
    func reload() {
        rebuild(from: environment.readReport())
    }

    /// For the directory watcher and the poll: rebuilds only when the report's bytes moved, and
    /// never under a turning wheel, whose landing a rebuild would throw away.
    func reloadIfChanged() {
        guard !isSpinning else { return }
        let data = environment.readReport()
        // A light switched since the last build changes the wheel without changing the bytes.
        guard data != drawnReport || environment.lightsOff() != drawnLightsOff else { return }
        rebuild(from: data)
    }

    /// The bytes the wheel was last built from, so an unchanged report rebuilds nothing.
    private var drawnReport: Data?
    /// The lights that were off when it was built.
    private var drawnLightsOff: Set<String> = []

    private func rebuild(from data: Data?) {
        drawnReport = data
        drawnLightsOff = environment.lightsOff()
        let keep = landedThing?.id
        guard let data, let decoded = ResolutionReport.decode(data) else {
            load = .unreadable
            replace(slots: [], keeping: nil)
            return
        }
        let report = decoded.withoutLights(drawnLightsOff)
        let ranking = environment.loadRanking()
        weighted = ranking != nil
        let entries = SideQuests.entries(from: report.resolutions, ranking: ranking)
        let wheel = SideQuests.wheel(SideQuests.things(from: entries), ranking: ranking)
        load = wheel.isEmpty ? .empty : .ready
        replace(slots: wheel, keeping: keep)
    }

    private func replace(slots wheel: [WheelSlot], keeping id: String?) {
        cancelSpin()
        slots = wheel
        let kept = id.flatMap { id in wheel.firstIndex { $0.thing.id == id } }
        if kept != landed { selectedEntry = 0 }
        landed = kept
        if let kept { restingPosition = Double(kept) }
    }

    /// Picks the next thing by weight and turns the reel to it. With Reduce Motion it lands at
    /// once, as the menubar flourish draws no motion then. Respinning is always allowed.
    func spinWheel() {
        guard let target = SideQuests.land(on: slots, roll: environment.roll()) else { return }
        cancelSpin()
        let duration = environment.reduceMotion() ? 0 : WheelSpin.standardDuration
        let motion = WheelSpin.toward(
            target, from: restingPosition, count: slots.count, duration: duration
        )
        guard duration > 0 else {
            finish(motion)
            return
        }
        spinToken += 1
        let token = spinToken
        spin = (motion, environment.now())
        landed = nil
        environment.after(duration) { [weak self] in
            guard let self, self.spinToken == token, let current = self.spin else { return }
            self.finish(current.motion)
        }
    }

    /// Stops the reel where it was going: the skip is to the answer, not to a new spin.
    func skip() {
        guard let current = spin else { return }
        finish(current.motion)
    }

    private func finish(_ motion: WheelSpin) {
        spinToken += 1
        spin = nil
        let count = max(slots.count, 1)
        // Kept small so the reel's number does not grow without bound across respins.
        restingPosition = Double(WheelSpin.slot(at: motion.to, count: count))
        landed = slots.isEmpty ? nil : WheelSpin.slot(at: motion.to, count: count)
        selectedEntry = 0
        copied = false
    }

    private func cancelSpin() {
        spinToken += 1
        spin = nil
    }

    /// The reel's position at `date`, for the view to draw.
    func position(at date: Date) -> Double {
        guard let current = spin else { return restingPosition }
        return current.motion.position(after: date.timeIntervalSince(current.started))
    }

    // MARK: - The detail panel, which works as the Resolutions window's does

    var showsSudoWarning: Bool {
        guard let thing = landedThing else { return false }
        return SideQuests.showsSudoWarning(for: thing, on: slots)
    }

    /// The URL the selected entry's command opens, under the main window's rule: a URL, or a
    /// bare `open <url>`, and nothing else.
    var openableURL: URL? {
        landedEntry.flatMap { ResolutionWindow.openableURL(from: $0.command) }
    }

    var revealPath: String? {
        guard openableURL == nil else { return nil }
        return landedEntry?.node.revealPath
    }

    func copyCommand() {
        guard let shown = landedEntry?.command, !shown.isEmpty else { return }
        copyRefusal = ""
        let command: String
        let withCredential: Bool
        switch CommandCredential.filled(shown, from: environment.mirrorCredentials) {
        case .command(let filled):
            (command, withCredential) = (filled, false)
        case .withCredential(let filled):
            (command, withCredential) = (filled, true)
        case .refused(let notice):
            copyRefusal = notice
            return
        }
        environment.copyToPasteboard(command, withCredential)
        copied = true
        environment.after(1.2) { [weak self] in self?.copied = false }
    }

    func openLink() {
        if let url = openableURL { environment.openURL(url) }
    }

    func reveal() {
        if let path = revealPath { environment.revealInFinder(path) }
    }

    /// The landed entry's pane, the same model the Resolutions pane draws. No outline shows the
    /// item's finding here, so the pane names it.
    var landedPane: PaneContent? {
        landedEntry.map { PaneContent.of($0.node, outlineShowsParent: false) }
    }

    var walkthroughText: String? {
        landedPane?.walkthroughText(in: walkthroughs)
    }

    var walkthroughUnavailableReason: String {
        Walkthrough.unavailableReason(
            key: landedEntry?.node.walkthroughKey ?? "", documentLoaded: walkthroughs != nil
        )
    }

    var canSnooze: Bool { environment.snooze != nil && landedThing != nil && !snoozing }

    /// Snoozes the landed thing for a day, then reads the report again and spins: a snoozed entry
    /// is off the wheel, so the next landing is somewhere else.
    func snoozeLanded() {
        guard let thing = landedThing, let snooze = environment.snooze, !snoozing else { return }
        snoozing = true
        snoozeNote = ""
        snooze(thing) { [weak self] failure in
            guard let self else { return }
            self.snoozing = false
            self.snoozeNote = failure ?? ""
            self.reload()
            self.spinWheel()
        }
    }
}
