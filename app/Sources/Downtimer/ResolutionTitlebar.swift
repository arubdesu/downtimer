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

/// Whether an update is downloaded and staged, which is the only time the title bar offers a
/// restart, and whether the one-time hand-over of a root-owned copy is on offer. The app delegate
/// copies both from the updater's `UpdateOffer`, so the title bar needs nothing the updater's
/// environment does and a fixture can set them directly.
@MainActor
final class StagedUpdate: ObservableObject {
    @Published var isStaged = false
    @Published var handoverOffered = false

    /// What the trailing slot draws: the restart outranks the hand-over, which cannot be on offer
    /// with a build staged anyway, since a root-owned copy stages nothing.
    var slotTitle: String? {
        if isStaged { return RestartToUpdatePill.title }
        return handoverOffered ? RestartToUpdatePill.handoverTitle : nil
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

/// The trailing slot: nothing at all until an update is staged, then a quiet button. The same
/// button, titled *Allow Updates…*, carries the one-time offer to hand a root-owned copy over.
struct RestartToUpdatePill: View {
    @ObservedObject var offer: StagedUpdate
    let action: () -> Void
    var handover: () -> Void = {}

    static let title = "Restart to Update"
    static let handoverTitle = "Allow Updates…"

    var body: some View {
        if let title = offer.slotTitle {
            Button(action: offer.isStaged ? action : handover) {
                Text(title)
                    .font(Font(NSFont.systemFont(ofSize: NSFont.smallSystemFontSize)))
                    .lineLimit(1)
                    .fixedSize()
                    .padding(.horizontal, 8)
                    .padding(.vertical, 2)
                    .background(
                        Capsule().fill(Color(nsColor: .quaternaryLabelColor))
                    )
            }
            .buttonStyle(.plain)
            .foregroundColor(Color(nsColor: .labelColor))
            .help(offer.isStaged
                ? localized("Quit and relaunch Downtimer on the update it has already downloaded")
                : localized(
                    "This copy belongs to root, so Downtimer cannot update it. Give it to you, once, with an administrator's password"
                ))
            .padding(.horizontal, 8)
            .fixedSize()
        }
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

/// Keeps the trailing accessory in the title bar exactly while an update is staged or the
/// hand-over is offered, sized to whichever title it draws.
///
/// Added and removed rather than hidden: an accessory that is present takes title-bar space even
/// when its content draws nothing, and the slot must not exist until there is something to offer.
@MainActor
final class UpdateSlot {
    private weak var host: TitlebarAccessoryHost?
    private let offer: StagedUpdate
    private let action: () -> Void
    private let handover: () -> Void
    private var installed: NSTitlebarAccessoryViewController?
    private var installedTitle: String?
    private var watching: AnyCancellable?

    init(
        offer: StagedUpdate, host: TitlebarAccessoryHost, action: @escaping () -> Void,
        handover: @escaping () -> Void = {}
    ) {
        self.offer = offer
        self.host = host
        self.action = action
        self.handover = handover
        // Both publish on willSet with the new value, and once now with the current one.
        watching = offer.$isStaged.combineLatest(offer.$handoverOffered).sink { [weak self] pair in
            MainActor.assumeIsolated { self?.apply(staged: pair.0, handover: pair.1) }
        }
    }

    private func apply(staged: Bool, handover offered: Bool) {
        guard let host else { return }
        let state = Self.state(staged: staged, handover: offered)
        let title = state.slotTitle
        guard title != installedTitle else { return }
        if let controller = installed,
            let index = host.titlebarAccessoryViewControllers.firstIndex(where: { $0 === controller }) {
            host.removeTitlebarAccessoryViewController(at: index)
        }
        installed = nil
        installedTitle = title
        guard title != nil else { return }
        let pill = NSHostingView(
            rootView: RestartToUpdatePill(offer: offer, action: action, handover: handover)
        )
        // Measured on a copy in the new state: the published values are not yet set on willSet.
        let measured = NSHostingView(rootView: RestartToUpdatePill(offer: state, action: {}))
            .fittingSize
        pill.frame = NSRect(origin: .zero, size: measured)
        let controller = NSTitlebarAccessoryViewController()
        controller.view = pill
        controller.layoutAttribute = .trailing
        host.addTitlebarAccessoryViewController(controller)
        installed = controller
    }

    private static func state(staged: Bool, handover: Bool) -> StagedUpdate {
        let offer = StagedUpdate()
        offer.isStaged = staged
        offer.handoverOffered = handover
        return offer
    }
}
