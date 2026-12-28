import AppKit
import Combine
import SwiftUI

/// Whether a finding's remedy needs expert knowledge to run safely. **The one place that decision
/// lives**: the Expert switch, both windows' filters and the header's hidden count all call
/// `requires`, so changing the criteria is an edit here and nowhere else.
///
/// A row is expert when the operator's table (`docs/resolution-ranking.md`, through
/// `ResolutionRanking.isExpert`: its category's box, or one of its command words) **or** one of
/// the code's `rules` marks it. The table has the final say over what it marks; the rules exist
/// for the cases a table of categories cannot state, and every one is listed where a person can
/// read it: the Expert switch's help names them and, for the report on screen, the rows they mark
/// beyond the table (`beyondTable`), and `tools/expert_rules.py` writes them into a generated
/// block of `docs/resolution-ranking.md`, which the docs audit keeps current.
///
/// Matched on the command text, because the command is what the operator would paste. `privileged`
/// in the report is not read: it is the daemon's own flag, and a second source would make two
/// places to change.
enum ExpertKnowledge {
    /// One code rule: what it matches in words, and the pattern a command matches.
    struct Rule {
        let name: String
        let regex: NSRegularExpression
    }

    /// The code's rules, each on one line in this form so `tools/expert_rules.py` can read them.
    /// `sudo` only as a command word - at the start, or after `&&`, `;`, `|` or `(` - so a path
    /// or an argument containing the letters is not a match.
    static let rules: [Rule] = [
        rule(name: "runs as root", pattern: #"(^\s*|[;&|(]\s*)sudo\s"#),
        rule(name: "writes an AutoPkg override", pattern: #"\bautopkg\s+make-override\b"#),
        rule(name: "edits an AutoPkg override", pattern: #"PlistBuddy\s+-c\s+['"]?(Set|Add)\s"#),
        rule(name: "rewrites a remote", pattern: #"\bgh\s+repo\s+sync\b"#),
        rule(name: "removes a directory tree", pattern: #"\brm\s+-rf\s"#),
        rule(name: "removes a checkout", pattern: #"\bworktree\s+remove\b"#),
    ]

    private static func rule(name: String, pattern: String) -> Rule {
        // A literal that does not compile is a programming error, not a state to handle.
        Rule(name: name, regex: try! NSRegularExpression(pattern: pattern))
    }

    /// The code rule `command` matches first, or nil.
    static func matchingRule(command: String) -> Rule? {
        let range = NSRange(command.startIndex..., in: command)
        return rules.first { $0.regex.firstMatch(in: command, range: range) != nil }
    }

    /// Whether `command` alone matches one of the code's rules.
    static func requires(command: String) -> Bool {
        matchingRule(command: command) != nil
    }

    /// Every command the row hands over: its own and each item's.
    private static func commands(_ resolution: Resolution) -> [String] {
        [resolution.command] + resolution.items.map(\.command)
    }

    /// Whether `resolution` needs expert knowledge: the table marks it, or a code rule matches
    /// its command or any item's.
    static func requires(_ resolution: Resolution, ranking: ResolutionRanking? = nil) -> Bool {
        commands(resolution).contains { command in
            requires(command: command)
                || ranking?.isExpert(category: resolution.category, command: command) == true
        }
    }

    /// Whether the main window leaves `resolution` out. Never a finding that blocks a light: the
    /// window is where a failing square is closed, and hiding the one row that closes it would
    /// leave a light failing for a reason nothing on screen names.
    static func hiddenFromMainWindow(
        _ resolution: Resolution, expert: Bool, ranking: ResolutionRanking? = nil
    ) -> Bool {
        !expert && !resolution.blocksLight && requires(resolution, ranking: ranking)
    }

    /// The findings Expert leaves in view: every one `hiddenFromMainWindow` is false for. **The
    /// one filter every count reads**: the sidebar's verdicts, the window header's category
    /// count and the status menu's *Resolutions… (n)* and light submenus, so all of them agree
    /// with what the outline can show. Expert on, nothing is left out.
    static func shown(
        _ findings: [Resolution], expert: Bool, ranking: ResolutionRanking? = nil
    ) -> [Resolution] {
        findings.filter { !hiddenFromMainWindow($0, expert: expert, ranking: ranking) }
    }

    /// The Expert switch as saved, for readers outside the window, such as the status menu.
    static func isOn(in preferences: PreferenceStore = AppIdentity.preferences) -> Bool {
        AppConfig.flag(
            AppConfig.expertPreferenceKey, default: AppConfig.defaultExpert, in: preferences
        )
    }

    /// The findings in `findings` that only a code rule marks, each with the rule: what the code
    /// decides beyond the operator's table, for the report on screen. With no table in the build,
    /// every finding a rule marks is beyond it.
    static func beyondTable(
        _ findings: [Resolution], ranking: ResolutionRanking?
    ) -> [(finding: Resolution, rule: String)] {
        findings.compactMap { finding in
            let byTable = commands(finding).contains {
                ranking?.isExpert(category: finding.category, command: $0) == true
            }
            guard !byTable,
                  let rule = commands(finding).lazy.compactMap({ matchingRule(command: $0) }).first
            else { return nil }
            return (finding, rule.name)
        }
    }

    /// The Expert switch's help: what Expert shows, the table and every code rule by name, and
    /// for this report the rows the rules mark beyond the table.
    static func switchHelp(beyond: [(finding: Resolution, rule: String)]) -> String {
        var text = localized("""
            Show findings that need expert knowledge. A finding is expert when the ranking table \
            marks it, or when one of these rules in the code does:
            """) + " " + rules.map(\.name).joined(separator: ", ") + "."
        guard !beyond.isEmpty else {
            return text + " " + localized("In this report the rules mark nothing the table does not.")
        }
        // Each category once, with the rule that marked its first finding.
        var seen = Set<String>()
        let named = beyond.filter { seen.insert($0.finding.category).inserted }.map {
            "\(SidebarCategory(rawValue: $0.finding.category)?.label ?? $0.finding.category) "
                + "(\($0.rule))"
        }
        text += " " + localized("Beyond the table in this report:") + " "
            + named.joined(separator: ", ") + "."
        return text
    }
}

/// The two title-bar choices for the Resolutions window, persisted in the preference domain.
///
/// `hidesQuiet` is *Hide Complete*: sidebar categories with nothing to do, fine or waiting leave
/// the column, while a category that was not checked stays. `hidesOptional` is *Hide Optional*,
/// the same button with Option held: it hides those too, and every finding no light waits on (▫)
/// with its dashed category, which is how the window opens, since that work is the Side Quests
/// window's. `expert` shows findings `ExpertKnowledge` marks; off, they are hidden from the main
/// window unless they block a light. `optionHeld` is not persisted: it is the key as it is now,
/// and only while the window is key, which is what reveals the Expert switch.
///
/// A menu landing on optional work shows it for that visit only (`showOptionalForThisVisit`):
/// the person's saved *Hide Optional* is not written, and `arrive` puts it back the next time
/// the window comes on screen. This model lives as long as the window controller, which
/// outlives a closed window, so the saved value has to be read again at arrival. A click on the
/// title-bar button is a choice and is saved, a visit's reveal included.
@MainActor
final class ResolutionDisplay: ObservableObject {
    @Published var hidesQuiet: Bool {
        didSet { persist(hidesQuiet, oldValue, AppConfig.hidesQuietPreferenceKey) }
    }
    @Published var hidesOptional: Bool {
        didSet { persist(hidesOptional, oldValue, AppConfig.hidesOptionalPreferenceKey) }
    }
    @Published var expert: Bool {
        didSet { persist(expert, oldValue, AppConfig.expertPreferenceKey) }
    }
    /// The lights whose sidebar switch is off (T48): their categories and outline headings are
    /// hidden, and the header line says which lights are shown. Saved as `ResolutionsHiddenLights`.
    @Published private(set) var hiddenLights: Set<String>
    @Published var optionHeld = false
    /// The Expert switch's help, which names every code rule and what they mark beyond the
    /// ranking table in the report on screen. The window rewrites it with each report.
    @Published var expertHelp = ExpertKnowledge.switchHelp(beyond: [])
    /// Called after either persisted choice changes, so the window rebuilds what it shows.
    var changed: (() -> Void)?
    private let preferences: PreferenceStore
    /// True while optional work is on screen because a landing asked for it, not the person's
    /// saved choice. `arrive` and the title-bar button both end it.
    private(set) var optionalShownForVisit = false
    /// Set while a change of `hidesOptional` is the visit's rather than the person's, so it is
    /// drawn and never written to the preference domain.
    private var keepsSavedChoice = false

    init(preferences: PreferenceStore) {
        self.preferences = preferences
        hidesQuiet = AppConfig.flag(
            AppConfig.hidesQuietPreferenceKey, default: AppConfig.defaultHidesQuiet,
            in: preferences
        )
        hidesOptional = AppConfig.flag(
            AppConfig.hidesOptionalPreferenceKey, default: AppConfig.defaultHidesOptional,
            in: preferences
        )
        expert = AppConfig.flag(
            AppConfig.expertPreferenceKey, default: AppConfig.defaultExpert, in: preferences
        )
        hiddenLights = Set(
            preferences.object(forKey: AppConfig.hiddenLightsPreferenceKey) as? [String] ?? []
        )
    }

    /// A light switch's click: saved at once, sorted so the stored array does not churn.
    func setLight(_ light: String, shown: Bool) {
        var next = hiddenLights
        if shown { next.remove(light) } else { next.insert(light) }
        guard next != hiddenLights, !lightsAreManaged else { return }
        hiddenLights = next
        preferences.set(next.sorted(), forKey: AppConfig.hiddenLightsPreferenceKey)
        changed?()
    }

    /// A profile forces the switches, so they are drawn as forced and cannot be moved.
    var lightsAreManaged: Bool {
        preferences.objectIsForced(forKey: AppConfig.hiddenLightsPreferenceKey)
    }

    /// A value a profile forces is shown and never editable, so its control is disabled.
    var hidesQuietIsManaged: Bool {
        preferences.objectIsForced(forKey: AppConfig.hidesQuietPreferenceKey)
            || preferences.objectIsForced(forKey: AppConfig.hidesOptionalPreferenceKey)
    }
    /// Anything is hidden, so the button offers *Show All*.
    var hidesAnything: Bool { hidesQuiet || hidesOptional }

    /// The button's click: *Show All* clears both; otherwise *Hide Complete*, or with Option held
    /// *Hide Optional*, which hides the complete categories too.
    func toggleHide() {
        let endsVisit = optionalShownForVisit
        optionalShownForVisit = false
        defer {
            // The click is saved even when it leaves `hidesOptional` where the visit put it, so
            // the saved value is the one the person now sees.
            if endsVisit {
                preferences.set(hidesOptional, forKey: AppConfig.hidesOptionalPreferenceKey)
            }
        }
        if hidesAnything {
            hidesOptional = false
            hidesQuiet = false
        } else {
            hidesOptional = optionHeld
            hidesQuiet = true
        }
    }

    /// Whether the Expert switch is drawn: while Option is held, and for as long as Expert is on,
    /// so a mode that changes what the window shows is never on out of sight.
    var showsExpertSwitch: Bool { optionHeld || expert }
    var expertIsManaged: Bool { preferences.objectIsForced(forKey: AppConfig.expertPreferenceKey) }

    /// A landing on optional work while it is hidden: shown now, the saved choice untouched.
    func showOptionalForThisVisit() {
        guard hidesOptional else { return }
        optionalShownForVisit = true
        keepsSavedChoice = true
        hidesOptional = false
        keepsSavedChoice = false
    }

    /// The window is coming on screen: a visit's reveal ends and the saved choice is drawn again.
    func arrive() {
        guard optionalShownForVisit else { return }
        optionalShownForVisit = false
        keepsSavedChoice = true
        hidesOptional = AppConfig.flag(
            AppConfig.hidesOptionalPreferenceKey, default: AppConfig.defaultHidesOptional,
            in: preferences
        )
        keepsSavedChoice = false
    }

    private func persist(_ value: Bool, _ oldValue: Bool, _ key: String) {
        guard value != oldValue else { return }
        if !keepsSavedChoice { preferences.set(value, forKey: key) }
        changed?()
    }
}

/// What the trailing title-bar slot draws, in order of rank: a staged build's restart, the
/// one-time hand-over, a look at the feed in progress, what a look asked for here found, and the
/// *Check for Updates* button Option reveals.
enum UpdateSlotState: Equatable {
    case restart
    case handover
    case checking
    case result(UpdateCheckResult)
    case checkButton

    var title: String {
        switch self {
        case .restart: return RestartToUpdatePill.title
        case .handover: return RestartToUpdatePill.handoverTitle
        case .checking: return RestartToUpdatePill.checkingTitle
        case .result(let result): return result.title
        case .checkButton: return RestartToUpdatePill.checkTitle
        }
    }
}

/// What a look asked for from the title bar found, from the line the updater recorded
/// (`UpdateOffer.note`): a short title for the slot and the whole line for its help.
struct UpdateCheckResult: Equatable {
    let title: String
    let note: String

    /// The most characters a result's title has: the title bar is too narrow for a whole failure
    /// line, so a longer one is cut with an ellipsis, and the help has all of it.
    static let titleLimit = 48

    /// The outcome and its reason, cut to `titleLimit`. A staged build is not a result: the slot
    /// turns into *Restart to Update* instead.
    init(note: String) {
        self.note = note
        let reason = { (prefix: String) in String(note.dropFirst(prefix.count)) }
        let title: String
        if note.hasPrefix("current: ") {
            title = localized("Up to date")
        } else if note.hasPrefix("failed: ") {
            title = localized("Check failed: \(reason("failed: "))")
        } else if note.hasPrefix("refused: ") {
            title = localized("Update refused: \(reason("refused: "))")
        } else if note.hasPrefix("updater idle: ") {
            title = localized("Updates off: \(reason("updater idle: "))")
        } else if note.hasPrefix("available: ") {
            // A look asked for here names the build in its window and downloads nothing.
            title = localized("Update available")
        } else if note.hasPrefix("build "), note.hasSuffix(" is staged") {
            // Staged but not offered: a health check is in flight, or the build was withdrawn.
            title = localized("Downloaded, not offered yet")
        } else {
            title = note.isEmpty ? localized("Checked") : note
        }
        self.title = title.count > Self.titleLimit
            ? String(title.prefix(Self.titleLimit - 1)) + "…" : title
    }
}

/// Whether an update is downloaded and staged, which is when the title bar offers a restart, and
/// whether the one-time hand-over of a root-owned copy is on offer. The app delegate copies both
/// from the updater's `UpdateOffer`, so the title bar needs nothing the updater's environment
/// does and a fixture can set them directly.
///
/// It also runs the title bar's *Check for Updates*: `optionHeld` is the window's Option key,
/// `checking` the updater's `isChecking`, and `checkNow` asks for a look and keeps its answer on
/// screen for `resultDuration`. `slot` is recomputed whenever any of them changes, so a watcher
/// of `$slot` gets the new state with the change.
@MainActor
final class StagedUpdate: ObservableObject {
    @Published var isStaged = false { didSet { recompute() } }
    @Published var handoverOffered = false { didSet { recompute() } }
    /// Option held while the Resolutions window is key, which reveals *Check for Updates*.
    @Published var optionHeld = false { didSet { recompute() } }
    /// A look at the feed runs, scheduled or asked for.
    @Published var checking = false { didSet { recompute() } }
    /// A look asked for here has not answered yet: the spinner stays when Option is released.
    @Published private(set) var asked = false { didSet { recompute() } }
    /// What the last look asked for here found, until `resultDuration` passes.
    @Published private(set) var result: UpdateCheckResult? { didSet { recompute() } }
    @Published private(set) var slot: UpdateSlotState?

    /// Long enough to read a short line, short enough that the slot is empty again soon after.
    static let resultDuration: TimeInterval = 5
    /// Bumped by every result, so an older result's timer does not clear a newer one.
    private var resultGeneration = 0

    /// What the trailing slot draws, nil for nothing at all.
    nonisolated static func slot(
        staged: Bool, handover: Bool, optionHeld: Bool, checking: Bool, asked: Bool,
        result: UpdateCheckResult?
    ) -> UpdateSlotState? {
        // The restart outranks the hand-over, which cannot be on offer with a build staged
        // anyway, since a root-owned copy stages nothing.
        if staged { return .restart }
        if handover { return .handover }
        // A scheduled look draws the spinner only while Option is held, so the slot does not
        // appear on its own once a day.
        if asked || (checking && optionHeld) { return .checking }
        if let result { return .result(result) }
        return optionHeld ? .checkButton : nil
    }

    var slotTitle: String? { slot?.title }

    private func recompute() {
        let next = Self.slot(
            staged: isStaged, handover: handoverOffered, optionHeld: optionHeld,
            checking: checking, asked: asked, result: result
        )
        if next != slot { slot = next }
    }

    /// The *Check for Updates* click: `look` is the updater's `check()`, which joins a look that
    /// is running rather than start a second, and `note` reads its answer afterwards. Nothing
    /// happens while a look asked for here is unanswered. Returns the task, which ends once the
    /// answer is on screen, for a test to await; the answer is cleared `resultDuration` later.
    @discardableResult
    func checkNow(
        look: @escaping @MainActor () async -> Void, note: @escaping @MainActor () -> String
    ) -> Task<Void, Never>? {
        guard !asked else { return nil }
        result = nil
        asked = true
        return Task { @MainActor in
            await look()
            let generation = finish(note: note())
            // Held for the few seconds: the model lives as long as the window controller.
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: UInt64(Self.resultDuration * 1_000_000_000))
                self.expire(generation: generation)
            }
        }
    }

    /// The look answered: a staged build shows its restart, anything else shows the result.
    /// Returns the result's generation, for `expire`.
    @discardableResult
    func finish(note: String) -> Int {
        resultGeneration += 1
        // The result before `asked`, so the slot goes from the spinner to the answer directly.
        result = isStaged ? nil : UpdateCheckResult(note: note)
        asked = false
        return resultGeneration
    }

    /// Clears the result `generation` put up, unless a newer one replaced it.
    func expire(generation: Int) {
        guard generation == resultGeneration else { return }
        result = nil
    }
}

/// The leading title-bar controls: *Hide* / *Show All*, then the Expert switch while Option is
/// held. Small and quiet, never modal: plain text buttons at the small control size.
struct ResolutionLeadingControls: View {
    @ObservedObject var display: ResolutionDisplay

    static let hideCompleteTitle = localized("Hide Complete")
    static let hideOptionalTitle = localized("Hide Optional")
    static let showTitle = localized("Show All")
    static let expertTitle = localized("Expert")

    /// The button's title in the current state; every candidate is laid out so the width is fixed.
    var hideTitle: String {
        if display.hidesAnything { return Self.showTitle }
        return display.optionHeld ? Self.hideOptionalTitle : Self.hideCompleteTitle
    }

    var body: some View {
        HStack(spacing: 10) {
            Button {
                display.toggleHide()
            } label: {
                // Every title drawn, all but one invisible, leading-aligned, so the button is as
                // wide as the widest and the switch beside it never moves.
                ZStack(alignment: .leading) {
                    ForEach(
                        [Self.hideCompleteTitle, Self.hideOptionalTitle, Self.showTitle], id: \.self
                    ) { title in
                        Text(title).opacity(title == hideTitle ? 1 : 0)
                    }
                }
                .lineLimit(1)
                .fixedSize()
                // Padded in every state, so the tint appearing never changes the width.
                .padding(.horizontal, 6)
                .padding(.vertical, 1)
                // Active while optional work is out of sight: the window is hiding things it
                // encourages, and the tint says so until Show All.
                .background(
                    Capsule().fill(Color.accentColor.opacity(display.hidesOptional ? 0.2 : 0))
                )
            }
            .buttonStyle(.borderless)
            .controlSize(.small)
            .foregroundColor(
                display.hidesOptional ? .accentColor : Color(nsColor: .secondaryLabelColor)
            )
            .disabled(display.hidesQuietIsManaged)
            .help(helpText)
            .accessibilityLabel(hideTitle)
            .accessibilityValue(display.hidesOptional ? localized("optional work hidden") : "")
            // Laid out always and drawn while Option is held or Expert is on, so the title bar
            // never reflows; invisible means not clickable and not announced.
            Toggle(Self.expertTitle, isOn: $display.expert)
                .toggleStyle(.switch)
                .controlSize(.mini)
                .font(Font(NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)))
                .foregroundColor(Color(nsColor: .secondaryLabelColor))
                .lineLimit(1)
                .fixedSize()
                .disabled(!display.showsExpertSwitch || display.expertIsManaged)
                .opacity(display.showsExpertSwitch ? 1 : 0)
                .accessibilityHidden(!display.showsExpertSwitch)
                .help(display.expertHelp)
        }
        .padding(.horizontal, 8)
        .fixedSize()
    }

    private var helpText: String {
        if display.hidesAnything {
            return "Show every category and every optional finding"
        }
        if display.optionHeld {
            return "Hide complete categories, and optional work no light waits on"
        }
        return "Hide categories with nothing to do, fine or waiting. Work and its commands "
            + "stay. Hold Option to hide optional work too."
    }
}

/// The trailing slot: nothing at all until there is something to offer, then a quiet button.
/// *Restart to Update* while a build is staged, *Allow Updates…* for the one-time hand-over of a
/// root-owned copy, and *Check for Updates* while Option is held, which turns into a spinner
/// while the look runs and then its answer for a few seconds.
struct RestartToUpdatePill: View {
    @ObservedObject var offer: StagedUpdate
    let action: () -> Void
    var handover: () -> Void = {}
    var check: () -> Void = {}

    static let title = "Restart to Update"
    static let handoverTitle = "Allow Updates…"
    static let checkTitle = localized("Check for Updates")
    static let checkingTitle = localized("Checking for Updates…")

    var body: some View {
        if let state = offer.slot {
            UpdateSlotContent(state: state, restart: action, handover: handover, check: check)
        }
    }
}

/// One state of the trailing slot, drawn from the state alone, so `UpdateSlot` can measure the
/// state it is about to show before the published value is set.
struct UpdateSlotContent: View {
    let state: UpdateSlotState
    var restart: () -> Void = {}
    var handover: () -> Void = {}
    var check: () -> Void = {}

    private var font: Font { Font(NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)) }

    var body: some View {
        Group {
            switch state {
            case .restart, .handover, .checkButton:
                Button(action: buttonAction) { capsule(Text(state.title)) }
                    .buttonStyle(.plain)
                    .foregroundColor(Color(nsColor: .labelColor))
                    .help(help)
            case .checking:
                capsule(HStack(spacing: 4) {
                    ProgressView().controlSize(.mini)
                    Text(state.title)
                })
                .foregroundColor(Color(nsColor: .secondaryLabelColor))
                .help(help)
                .accessibilityElement(children: .combine)
            case .result(let result):
                capsule(Text(result.title))
                    .foregroundColor(Color(nsColor: .secondaryLabelColor))
                    .help(result.note)
                    .accessibilityLabel(result.note)
            }
        }
        .padding(.horizontal, 8)
        .fixedSize()
    }

    private var buttonAction: () -> Void {
        switch state {
        case .restart: return restart
        case .handover: return handover
        default: return check
        }
    }

    private var help: String {
        switch state {
        case .restart:
            return localized("Quit and relaunch Downtimer on the update it has already downloaded")
        case .handover:
            return localized(
                "This copy belongs to root, so Downtimer cannot update it. Give it to you, once, with an administrator's password"
            )
        case .checkButton:
            return localized("Look at the update feed now, rather than at the next daily look")
        default:
            return localized("Looking at the update feed")
        }
    }

    private func capsule<Content: View>(_ content: Content) -> some View {
        content
            .font(font)
            .lineLimit(1)
            .padding(.horizontal, 8)
            .padding(.vertical, 2)
            .background(Capsule().fill(Color(nsColor: .quaternaryLabelColor)))
    }
}

/// What a title-bar accessory is added to and removed from. `NSWindow` is one; a test hands
/// in a fake, because building a real window in a test is a step from touching `NSApp`.
@MainActor
protocol TitlebarAccessoryHost: AnyObject {
    var titlebarAccessoryViewControllers: [NSTitlebarAccessoryViewController] { get }
    func addTitlebarAccessoryViewController(_ childViewController: NSTitlebarAccessoryViewController)
    func removeTitlebarAccessoryViewController(at index: Int)
}

extension NSWindow: TitlebarAccessoryHost {}

enum ResolutionTitlebar {
    /// The leading accessory, sized once: `ResolutionLeadingControls` lays out the same width
    /// whatever its state, so no later change has to resize the title bar.
    @MainActor
    static func leadingAccessory(display: ResolutionDisplay) -> NSTitlebarAccessoryViewController {
        accessory(NSHostingView(rootView: ResolutionLeadingControls(display: display)), .leading)
    }

    @MainActor
    static func accessory(
        _ host: NSView, _ attribute: NSLayoutConstraint.Attribute
    ) -> NSTitlebarAccessoryViewController {
        host.frame = NSRect(origin: .zero, size: host.fittingSize)
        let controller = NSTitlebarAccessoryViewController()
        controller.view = host
        controller.layoutAttribute = attribute
        return controller
    }
}

/// Keeps the trailing accessory in the title bar exactly while the slot has something to draw
/// (`StagedUpdate.slot`), sized to that state.
///
/// Added and removed rather than hidden: an accessory that is present takes title-bar space even
/// when its content draws nothing, and the slot must not exist until there is something to offer.
@MainActor
final class UpdateSlot {
    private weak var host: TitlebarAccessoryHost?
    private let offer: StagedUpdate
    private let action: () -> Void
    private let handover: () -> Void
    private let check: () -> Void
    private var installed: NSTitlebarAccessoryViewController?
    private var installedState: UpdateSlotState?
    private var watching: AnyCancellable?

    init(
        offer: StagedUpdate, host: TitlebarAccessoryHost, action: @escaping () -> Void,
        handover: @escaping () -> Void = {}, check: @escaping () -> Void = {}
    ) {
        self.offer = offer
        self.host = host
        self.action = action
        self.handover = handover
        self.check = check
        // Publishes on willSet with the new value, and once now with the current one.
        watching = offer.$slot.sink { [weak self] state in
            MainActor.assumeIsolated { self?.apply(state) }
        }
    }

    private func apply(_ state: UpdateSlotState?) {
        guard let host, state != installedState else { return }
        if let controller = installed,
            let index = host.titlebarAccessoryViewControllers.firstIndex(where: { $0 === controller }) {
            host.removeTitlebarAccessoryViewController(at: index)
        }
        installed = nil
        installedState = state
        guard let state else { return }
        let pill = NSHostingView(
            rootView: RestartToUpdatePill(
                offer: offer, action: action, handover: handover, check: check
            )
        )
        // Measured from the state itself: the published value is not yet set on willSet.
        let measured = NSHostingView(rootView: UpdateSlotContent(state: state)).fittingSize
        pill.frame = NSRect(origin: .zero, size: measured)
        let controller = NSTitlebarAccessoryViewController()
        controller.view = pill
        controller.layoutAttribute = .trailing
        host.addTitlebarAccessoryViewController(controller)
        installed = controller
    }
}
