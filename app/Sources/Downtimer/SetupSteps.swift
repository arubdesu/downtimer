import AppKit

/// What each of setup's five steps asks a person to do, for the status menu's *Setup* submenu and
/// Settings → Setup alike, under decision *Setup is five steps in the order each one can be done,
/// and each missing step has an action*.
///
/// A missing step gets one action: open a releases page, or copy a command to the clipboard.
/// Downtimer never runs an install itself. A step whose command needs an earlier step (osquery and
/// the macadmins extension are installed with AutoPkg, whose `repo-add` needs the Command Line
/// Tools' git) gets no action while that earlier step is missing, and says which one to add first.
enum SetupSteps {
    enum Action: Equatable {
        case openURL(URL)
        case copyCommand(String)

        var title: String {
            switch self {
            case .openURL: return localized("Open Releases Page")
            case .copyCommand: return localized("Copy Command")
            }
        }

        /// The button's title for a moment after it was clicked.
        var doneTitle: String {
            switch self {
            case .openURL: return localized("Opened")
            case .copyCommand: return localized("Copied")
            }
        }

        /// The menu's row for the action: its title and what it opens or copies.
        var menuTitle: String {
            switch self {
            case .openURL(let url): return title + " — " + (url.host ?? "") + url.path
            case .copyCommand(let command): return title + ": " + command
            }
        }

        /// What the row says once the action ran.
        var confirmation: String {
            switch self {
            case .openURL(let url):
                return localized("Opened \(url.absoluteString) in your browser.")
            case .copyCommand(let command):
                return localized("Copied \(command). Paste it into Terminal to run it.")
            }
        }
    }

    /// One step as a row: the probe's line for it, whether it is present, what adding it unlocks
    /// or what has to come first, and its action while it is missing and nothing blocks it.
    struct Row: Equatable {
        let milestone: SetupProgress.Milestone
        let line: String
        let isPresent: Bool
        let hint: String
        let action: Action?
        /// The earlier steps still missing that this one's command needs.
        let waitingOn: [SetupProgress.Milestone]
    }

    static let pythonReleases = URL(string: "https://github.com/macadmins/python/releases/latest")!
    static let autopkgReleases = URL(string: "https://github.com/autopkg/autopkg/releases/latest")!
    /// MacAdmins Python's AutoPkg `.install` command, nil until upstream publishes a recipe. Set
    /// it here and the first row copies it once AutoPkg and the Command Line Tools are present,
    /// and opens the releases page until then.
    static let pythonInstallCommand: String? = nil
    static let commandLineToolsCommand = "xcode-select --install"
    /// com.github.keeleysam.recipes.osquery.install. Its download recipe checks the pkg with
    /// CodeSignatureVerifier against "Developer ID Installer: OSQUERY A Series of LF Projects,
    /// LLC (3522FA9PXF)".
    static let osqueryCommand = "autopkg repo-add keeleysam-recipes && autopkg run osquery.install"
    /// com.github.zentralpro.install.macadmins-extension. Its download recipe checks
    /// macadmins_extension.ext against a requirement for Team ID T4SK8ZXCXG, and its pkg installs
    /// it to /opt/osquery-extensions/macadmins_extension.ext, the path `ToolProbe` looks at.
    static let extensionCommand =
        "autopkg repo-add zentral-recipes && autopkg run macadmins-extension.install"

    /// The step's name as a sentence reads it.
    static func name(_ milestone: SetupProgress.Milestone) -> String {
        switch milestone {
        case .checksRun: return localized("MacAdmins Python")
        case .autopkg: return localized("AutoPkg")
        case .commandLineTools: return localized("the Command Line Tools")
        case .osquery: return localized("osquery")
        case .sofa: return localized("the macadmins extension")
        }
    }

    /// The earlier steps a step's command runs on.
    static func prerequisites(_ milestone: SetupProgress.Milestone) -> [SetupProgress.Milestone] {
        switch milestone {
        case .osquery, .sofa: return [.autopkg, .commandLineTools]
        case .checksRun: return pythonInstallCommand == nil ? [] : [.autopkg, .commandLineTools]
        case .autopkg, .commandLineTools: return []
        }
    }

    /// The step's action, and the prerequisites still missing; the action is nil while any is.
    /// MacAdmins Python falls back to its releases page rather than waiting, because nothing
    /// runs without it.
    static func action(
        for milestone: SetupProgress.Milestone, missing: Set<SetupProgress.Milestone>
    ) -> (Action?, [SetupProgress.Milestone]) {
        let waiting = prerequisites(milestone).filter { missing.contains($0) }
        switch milestone {
        case .checksRun:
            guard let command = pythonInstallCommand, waiting.isEmpty else {
                return (.openURL(pythonReleases), [])
            }
            return (.copyCommand(command), [])
        case .autopkg: return (.openURL(autopkgReleases), [])
        case .commandLineTools: return (.copyCommand(commandLineToolsCommand), [])
        case .osquery:
            return waiting.isEmpty ? (.copyCommand(osqueryCommand), []) : (nil, waiting)
        case .sofa:
            return waiting.isEmpty ? (.copyCommand(extensionCommand), []) : (nil, waiting)
        }
    }

    /// "Add AutoPkg and the Command Line Tools first: this command runs AutoPkg."
    static func waitingText(_ waiting: [SetupProgress.Milestone]) -> String {
        let names = waiting.map(name).joined(separator: " and ")
        return localized("Add \(names) first: this command runs AutoPkg.")
    }

    /// Every measured step, in setup's order. A step not measured yet has no row. The Command
    /// Line Tools' row is the Git light's `git` finding when that light is on and its git is
    /// missing, because that finding already says why; otherwise it is the tools' own git.
    static func rows(probe: ToolProbe.Result) -> [Row] {
        let segments = SetupProgress.state(probe: probe, gitEnabled: false, gitHasRun: false)
            .segments
        let git = probe.findings.first { $0.tool.name == "git" }
        let gitMissing = git.map { !$0.isPresent } ?? false
        // compactMap over each milestone and its segment: the row, or nil when not measured.
        let pairs = Array(zip(SetupProgress.Milestone.allCases, segments))
        let missing = Set(pairs.filter { $0.1 == .empty }.map(\.0))
            .union(gitMissing ? [.commandLineTools] : [])
        return pairs.compactMap { milestone, segment -> Row? in
            let line: String
            let present: Bool
            var hint: String
            if let toolName = milestone.toolName {
                guard let finding = probe.findings.first(where: { $0.tool.name == toolName })
                else { return nil }
                line = finding.line
                present = finding.isPresent
                hint = probe.hint(for: finding.tool)
            } else if let git, gitMissing {
                line = git.line
                present = false
                hint = probe.hint(for: git.tool)
            } else {
                guard segment != .unmeasured else { return nil }
                present = segment == .filled
                line = present
                    ? (git?.line ?? "Command Line Tools — \(ToolProbe.commandLineToolsGit)")
                    : "Command Line Tools — not found at \(ToolProbe.commandLineToolsGit)"
                hint = localized("Install the Command Line Tools so AutoPkg can add recipe repos")
            }
            guard !present else {
                return Row(
                    milestone: milestone, line: line, isPresent: true, hint: hint, action: nil,
                    waitingOn: []
                )
            }
            var (action, waiting) = Self.action(for: milestone, missing: missing)
            // A `git` that is missing while the tools' git exists is a path set on the
            // Dependencies tab, which installing the tools again does not change.
            if milestone == .commandLineTools, segment == .filled {
                action = nil
                hint += localized(". Its path is set on the Dependencies tab")
            }
            return Row(
                milestone: milestone, line: line, isPresent: false, hint: hint, action: action,
                waitingOn: waiting
            )
        }
    }

    /// Opens the page or copies the command. Never runs anything.
    static func perform(
        _ action: Action,
        openURL: (URL) -> Void = { NSWorkspace.shared.open($0) },
        copy: (String) -> Void = { command in
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(command, forType: .string)
        }
    ) {
        switch action {
        case .openURL(let url): openURL(url)
        case .copyCommand(let command): copy(command)
        }
    }
}

/// A `SetupSteps.Action` as an `NSMenuItem.representedObject`, which wants a class.
final class SetupActionBox: NSObject {
    let action: SetupSteps.Action
    init(_ action: SetupSteps.Action) { self.action = action }
}
