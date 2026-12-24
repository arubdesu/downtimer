import AppKit
import SwiftUI

/// The Side Quests window: a wheel on the left (`WheelView`) that lands on one thing, and on the
/// right that thing's findings in a panel that reads and acts as the Resolutions window's pane does, so
/// using one teaches the other. Everything it does lives in `SideQuestsModel`.
struct SideQuestsView: View {
    @ObservedObject var model: SideQuestsModel
    /// The wheel's sound and contrast; the system's own unless a test injects one.
    let feedback: WheelFeedback

    @MainActor
    init(model: SideQuestsModel, feedback: WheelFeedback? = nil) {
        self.model = model
        self.feedback = feedback ?? WheelFeedback()
    }

    static let wheelWidth: CGFloat = 240
    static let rowHeight: CGFloat = 44
    /// Rows drawn above and below the middle one. Five in view: enough to read as a reel.
    static let rowsAround = 2

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(model.headerText).font(Font(Typography.body)).foregroundColor(.secondary)
                .lineLimit(4).fixedSize(horizontal: false, vertical: true)
            HStack(alignment: .top, spacing: 16) {
                WheelView(model: model, feedback: feedback).frame(width: Self.wheelWidth)
                Detail(model: model)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    /// "2 findings · Git repos, pre-commit": what landing here would mean, on one line.
    static func summary(_ thing: SideQuestThing) -> String {
        let count = thing.entries.count
        var seen = Set<String>()
        // Each category's label once, in the order its entries come.
        let labels = thing.entries.map(\.finding.category).filter { seen.insert($0).inserted }
            .map { SidebarCategory(rawValue: $0)?.label ?? $0 }
        return localized("\(count) findings") + " · "
            + labels.joined(separator: ", ")
    }

    /// The landed thing and its findings. A view of its own, observing the model, so a test can
    /// measure how it wraps once something has been landed on.
    struct Detail: View {
        @ObservedObject var model: SideQuestsModel
        @State private var showingWalkthrough = false

        var body: some View {
            VStack(alignment: .leading, spacing: 8) {
                if let thing = model.landedThing, let entry = model.landedEntry {
                    heading(thing)
                    if thing.entries.count > 1 { entryList(thing) }
                    pane(entry)
                } else {
                    Text(model.isSpinning ? localized("Spinning…")
                        : localized("Spin the wheel to pick something to work on."))
                        .font(Font(Typography.body)).foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }

        private func heading(_ thing: SideQuestThing) -> some View {
            VStack(alignment: .leading, spacing: 2) {
                Text(thing.name).font(Font(Typography.heading)).lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                if !thing.path.isEmpty, thing.path != thing.name {
                    Text(thing.path).font(Font(Typography.secondary)).foregroundColor(.secondary)
                        .lineLimit(3).textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }

        /// One row per finding here, as the outline lists a finding's items: a click selects it
        /// and the pane below follows, the way selecting a row fills the main window's pane.
        private func entryList(_ thing: SideQuestThing) -> some View {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(thing.entries.indices, id: \.self) { index in
                    let selected = index == model.selectedEntry
                    Button { model.selectedEntry = index } label: {
                        Text(OutlineNode.finding(thing.entries[index].finding).title)
                            .font(Font(Typography.body)).lineLimit(2)
                            .fixedSize(horizontal: false, vertical: true)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 2).padding(.horizontal, 6)
                            .background(RoundedRectangle(cornerRadius: 4)
                                .fill(selected ? Color.accentColor.opacity(0.2) : Color.clear))
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(selected ? .isSelected : [])
                }
            }
        }

        /// *More* or *Less*, under the summary.
        private var moreButton: some View {
            Button { model.moreExpanded.toggle() } label: {
                Label(
                    model.moreExpanded ? localized("Less") : localized("More"),
                    systemImage: model.moreExpanded ? "chevron.down" : "chevron.right"
                )
            }
            .buttonStyle(.borderless).controlSize(.small)
            .foregroundColor(.secondary)
            .accessibilityLabel(model.moreExpanded
                ? localized("Show less of this finding")
                : localized("Show more of this finding"))
        }

        /// The main window's pane, drawn from the same `PaneContent` in its order: what it is
        /// beside the (i), *More*, the command, the remove command, the note, then the buttons.
        private func pane(_ entry: SideQuestEntry) -> some View {
            let content = PaneContent.of(entry.node, outlineShowsParent: false)
            return VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .top, spacing: 8) {
                    // Scrolled rather than truncated, as the main pane is: some findings explain
                    // themselves in several paragraphs once *More* is open.
                    // *More* under the summary and what it opens under *More*, so the text
                    // opens downward from the disclosure clicked, as in the main pane.
                    ScrollView {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(content.summary)
                                .font(Font(Typography.body)).textSelection(.enabled)
                                .fixedSize(horizontal: false, vertical: true)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            if !content.more.isEmpty {
                                moreButton
                                if model.moreExpanded {
                                    Text(content.more)
                                        .font(Font(Typography.body)).textSelection(.enabled)
                                        .fixedSize(horizontal: false, vertical: true)
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                        }
                    }
                    .frame(minHeight: 54, maxHeight: .infinity)
                    walkthroughButton
                }
                Text(content.commandLine)
                    .font(Font(Typography.mono)).textSelection(.enabled).lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)
                if let removal = content.secondStep {
                    Text(removal.label).font(Font(Typography.body)).italic()
                        .foregroundColor(.secondary).lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(removal.command).font(Font(Typography.mono)).foregroundColor(.secondary)
                        .textSelection(.enabled).lineLimit(4).truncationMode(.tail)
                        .fixedSize(horizontal: false, vertical: true)
                }
                // The path is in the heading above already, so only the rest of the note.
                let note = content.note.split(separator: "\n").map(String.init)
                    .filter { $0 != model.landedThing?.path }.joined(separator: "\n")
                if !note.isEmpty {
                    Text(note).font(Font(Typography.secondary))
                        .foregroundColor(.secondary).lineLimit(4)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if model.showsSudoWarning {
                    Text(localized("""
                        This one needs sudo: it changes the Mac as an administrator. Read the \
                        command and its walkthrough before you run it.
                        """))
                        .font(Font(Typography.secondary)).lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                buttons(entry, copyTitle: content.copyTitle)
            }
        }

        private var walkthroughButton: some View {
            let text = model.walkthroughText
            return Button { showingWalkthrough = true } label: {
                Image(systemName: "info.circle")
            }
            .buttonStyle(.borderless)
            .disabled(text == nil)
            .help(text == nil ? model.walkthroughUnavailableReason : "How to do this, step by step")
            .accessibilityLabel(localized("How to do this"))
            .popover(isPresented: $showingWalkthrough, arrowEdge: .trailing) {
                ScrollView {
                    Text(text ?? "").font(Font(Typography.mono)).textSelection(.enabled)
                        .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(width: 560, height: 440)
            }
        }

        private func buttons(_ entry: SideQuestEntry, copyTitle: String) -> some View {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 10) {
                    Button(model.copied ? "Copied" : copyTitle) { model.copyCommand() }
                        .disabled(entry.command.isEmpty)
                    if let url = model.openableURL {
                        Button(ResolutionWindow.openTitle(for: url)) { model.openLink() }
                    } else if model.revealPath != nil {
                        Button(localized("Reveal in Finder")) { model.reveal() }
                    }
                    Spacer(minLength: 0)
                    if model.canSnooze {
                        Button(localized("Snooze for a Day")) { model.snoozeLanded() }
                            .help(localized("""
                                Snooze everything on this thing for a day; the wheel spins again
                                """))
                    }
                }
                if !model.copyRefusal.isEmpty {
                    Text(model.copyRefusal).font(Font(Typography.secondary))
                        .foregroundColor(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                if !model.snoozeNote.isEmpty {
                    Text(model.snoozeNote).font(Font(Typography.secondary)).foregroundColor(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}

/// The window around `SideQuestsView`, opened from the Resolutions window and the status menu.
@MainActor
final class SideQuestsWindow: NSObject, NSWindowDelegate {
    private var window: NSWindow?
    let model: SideQuestsModel
    private static let contentSize = NSSize(width: 820, height: 520)
    /// The wheel's column, the pane's buttons beside nothing, and five reel rows under the header.
    static let minimumContentSize = NSSize(width: 640, height: 420)

    init(model: SideQuestsModel? = nil) {
        // Built here rather than as a default argument, which is not evaluated on the main actor.
        var environment = SideQuestsModel.Environment()
        environment.snooze = SideQuestSnooze.run
        environment.lightsOff = { AppConfig.load().lightsOff }
        self.model = model ?? SideQuestsModel(environment: environment)
        super.init()
    }

    /// Opens the window and spins: the wheel is the point of opening it. A window already open
    /// keeps its landing, because a second request is a person coming back to what they had.
    func show() {
        if let existing = window {
            model.reload()
            existing.makeKeyAndOrderFront(nil)
            MainMenu.beginWindowedSession()
            return
        }
        model.reload()
        let created = NSWindow(
            contentRect: NSRect(origin: .zero, size: Self.contentSize),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        created.title = localized("Downtimer — Side Quests")
        created.contentMinSize = Self.minimumContentSize
        created.delegate = self
        created.isReleasedWhenClosed = false
        created.center()
        created.contentView = Self.hostingView(for: model)
        window = created
        created.makeKeyAndOrderFront(nil)
        MainMenu.beginWindowedSession()
        model.spinWheel()
    }

    /// Called by the app's directory watcher, as the Resolution window's refresh is.
    func refreshIfVisible() {
        guard window?.isVisible == true else { return }
        model.reloadIfChanged()
    }

    func windowWillClose(_ notification: Notification) {
        DispatchQueue.main.async { MainMenu.endWindowedSessionIfLastWindow() }
    }

    /// The window's view for `model`, as the window and the layout check build it.
    ///
    /// No published size, as Settings → Repositories: SwiftUI takes the minimum per axis from a
    /// zero proposal, so the header and the panel at no width at all made a minimum height of
    /// 690pt for the layout fixture against 420pt at the window's minimum width, and a required
    /// constraint of that would hold the window taller than `contentMinSize`. `LayoutTests`
    /// measures the view at that width instead.
    static func hostingView(for model: SideQuestsModel) -> NSView {
        let host = NSHostingView(rootView: SideQuestsView(model: model))
        host.sizingOptions = []
        return host
    }
}

/// Snoozes a wheel thing through `daemon/snoozes.py`, one entry at a time, as the Resolutions
/// window's pane does for one row: each entry's item when it has one, else its finding.
@MainActor
enum SideQuestSnooze {
    static func run(_ thing: SideQuestThing, completion: @escaping @MainActor (String?) -> Void) {
        guard let script = DaemonLocator.resolveSnoozes() else {
            completion("snoozes.py is in neither the app bundle nor "
                + StatusStore.supportDirectory.path)
            return
        }
        guard let python = DaemonLocator.resolvePython() else {
            completion("\(DaemonLocator.pythonPath()) is missing")
            return
        }
        // A map of each entry to the target the pane would snooze for the same row.
        let targets = thing.entries.map { entry in
            SnoozeTarget(
                category: entry.finding.category, title: entry.finding.title,
                itemName: entry.item?.name, itemPath: entry.item?.path, snoozeIDs: [],
                untilUTC: ""
            )
        }
        next(targets[...], script: script, python: python, completion: completion)
    }

    /// One at a time: each run takes the state lock, so runs side by side would only queue.
    private static func next(
        _ remaining: ArraySlice<SnoozeTarget>, script: String, python: String,
        completion: @escaping @MainActor (String?) -> Void
    ) {
        guard let target = remaining.first else {
            completion(nil)
            return
        }
        var environment = ProcessInfo.processInfo.environment
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        let arguments = SnoozeRunner.arguments(
            script: script, target: target, choice: .snooze(.day)
        )
        do {
            try RecheckRunner.start(
                executable: python, arguments: arguments, environment: environment
            ) { run in
                Task { @MainActor in
                    if let failure = SnoozeRunner.failure(exitStatus: run.exitStatus) {
                        completion(failure)
                        return
                    }
                    next(remaining.dropFirst(), script: script, python: python,
                         completion: completion)
                }
            }
        } catch {
            completion("the snooze would not start: " + error.localizedDescription)
        }
    }
}
