import AppKit

/// What each of setup's five steps asks a person to do, for the status menu's *Setup* submenu and
/// Settings → Setup alike, under decision *Setup is five steps in the order each one can be done,
/// and each missing step has an action*.
///
/// A missing step gets an action: open a pkg's download in the browser, or copy a command to the
/// clipboard. AutoPkg's and MacAdmins Python's steps have two, the pkg's download and then the
/// command that checks and installs what was downloaded, with notes on how their pkg installs.
/// Downtimer never downloads or installs anything itself. AutoPkg comes first because it runs on
/// its own bundled Python and can install the rest. A step whose command needs an earlier step
/// (osquery and the macadmins extension are installed with AutoPkg, whose `repo-add` needs the
/// Command Line Tools' git) gets no action while that earlier step is missing, and says which one
/// to add first.
enum SetupSteps {
    enum Action: Equatable {
        /// A pkg's own link, which the browser saves to its downloads folder.
        case download(URL)
        case copyCommand(String)

        var title: String {
            switch self {
            case .download: return localized("Download")
            case .copyCommand: return localized("Copy Command")
            }
        }

        /// The button's title for a moment after it was clicked.
        var doneTitle: String {
            switch self {
            case .download: return localized("Opened")
            case .copyCommand: return localized("Copied")
            }
        }

        /// The menu's row for the action: its title and what it opens or copies, a long command
        /// by its summary so the menu stays narrow.
        var menuTitle: String {
            switch self {
            case .download(let url): return title + " " + url.lastPathComponent
            case .copyCommand(let command): return title + ": " + SetupSteps.shown(command)
            }
        }

        /// What the row says once the action ran.
        var confirmation: String {
            switch self {
            case .download(let url):
                let name = url.lastPathComponent
                return localized("Opened the download of \(name) in your browser.")
            case .copyCommand(let command) where SetupSteps.downloadedPkg(command) != nil:
                let name = SetupSteps.downloadedPkg(command) ?? ""
                return localized("""
                    Copied the command that checks and installs \(name). Paste it into Terminal \
                    once the download finishes.
                    """)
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
        /// How the step's pkg installs, a sentence per line, empty for most steps.
        var notes: [String] = []
        let action: Action?
        /// A second action after `action`: the command that checks and installs what a
        /// download saved.
        var followUp: Action? = nil
        /// `action` then `followUp`, the order the menu and the buttons show them.
        var actions: [Action] { [action, followUp].compactMap { $0 } }
        /// The earlier steps still missing that this one's command needs.
        let waitingOn: [SetupProgress.Milestone]
    }

    /// AutoPkg's release pkg, pinned. It has no signature (`pkgutil --check-signature` prints
    /// "no signature"), so the SHA-256 is its only integrity check. To move the pin, read the
    /// newest release's asset and its digest with
    /// `gh api repos/autopkg/autopkg/releases/latest --jq '.tag_name, .assets[].digest'`, download
    /// the pkg and check that `shasum -a 256` prints the same digest, then change the version and
    /// the SHA-256 here and the docs that name the version.
    static let autopkgVersion = "3.0.0"
    static let autopkgPkgSHA256 = "cd554cc4b807dec7fb0aee73fe9ab0cddf764e215fb6f10c1b7f7d263c52f8cf"
    static let autopkgPkgName = "autopkg-\(autopkgVersion).pkg"
    static let autopkgPkgURL = URL(
        string: "https://github.com/autopkg/autopkg/releases/download/v\(autopkgVersion)/"
            + autopkgPkgName
    )!
    /// Checks the downloaded pkg's SHA-256, then installs it.
    static let autopkgCommand = downloadedPkgCommand(
        autopkgPkgName,
        check: "echo \"\(autopkgPkgSHA256)  $p\" | shasum -a 256 -c && "
    )
    /// MacAdmins Python's release pkg, pinned. It is signed by "Developer ID Installer: Mac
    /// Admins Open Source (T4SK8ZXCXG)" and notarized, so the signature is the integrity check.
    /// `sudo installer` in Terminal installs it without the Rosetta 2 prompt Installer.app shows
    /// on Apple silicon (its Distribution has no `hostArchitectures`, macadmins/python#85),
    /// measured on 2026-12-26 on a VM without Rosetta. To move the pin, read the newest 3.15
    /// release's asset with `gh release view -R macadmins/python --json tagName,assets`, then
    /// change the version here and the docs that name it.
    static let pythonVersion = "3.15.1.80795"
    static let pythonSigner = "Developer ID Installer: Mac Admins Open Source (T4SK8ZXCXG)"
    static let pythonPkgName = "python_recommended_signed-\(pythonVersion).pkg"
    static let pythonPkgURL = URL(
        string: "https://github.com/macadmins/python/releases/download/v\(pythonVersion)/"
            + pythonPkgName
    )!
    /// Checks the downloaded pkg's signer, then installs it. `grep -qF` answers for the pipe, so
    /// an unsigned pkg, whose `pkgutil` fails, fails the check too.
    static let pythonCommand = downloadedPkgCommand(
        pythonPkgName,
        check: "pkgutil --check-signature \"$p\" | grep -qF \"\(pythonSigner)\" || { echo "
            + "\"\(pythonPkgName) is not signed by Mac Admins Open Source (T4SK8ZXCXG), so it is "
            + "not installed.\"; false; } && "
    )

    /// Checks and installs a pkg the browser saved to ~/Downloads, the way a person would by
    /// hand: nothing is downloaded by the command. A pkg not there is said, with how to point the
    /// command at another folder, and a pkg that fails `check` stops before `installer`.
    static func downloadedPkgCommand(_ name: String, check: String) -> String {
        "p=~/Downloads/\(name); if [ ! -f \"$p\" ]; then echo \"\(name) is not in ~/Downloads. "
            + "If your browser saves downloads somewhere else, replace ~/Downloads in this "
            + "command with that folder.\"; else \(check)sudo installer -pkg \"$p\" -target /; fi"
    }

    /// The pkg a downloaded-pkg command installs, nil for any other command.
    static func downloadedPkg(_ command: String) -> String? {
        switch command {
        case autopkgCommand: return autopkgPkgName
        case pythonCommand: return pythonPkgName
        default: return nil
        }
    }

    /// The command that installs what a download saved, nil for any other action.
    static func followUp(_ action: Action?) -> Action? {
        switch action {
        case .download(autopkgPkgURL): return .copyCommand(autopkgCommand)
        case .download(pythonPkgURL): return .copyCommand(pythonCommand)
        default: return nil
        }
    }
    /// MacAdmins Python's AutoPkg `.install` command, nil until smithjw-recipes merges one that
    /// installs without the Rosetta 2 prompt (autopkg/smithjw-recipes#99), when it is
    /// "autopkg repo-add smithjw-recipes && autopkg run Mac_Admins_Python.install". Set it here
    /// and the third row copies it once AutoPkg and the Command Line Tools are present, and offers
    /// the pinned pkg's download and `pythonCommand` until then.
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
        case .autopkg: return localized("AutoPkg")
        case .commandLineTools: return localized("the Command Line Tools")
        case .checksRun: return localized("MacAdmins Python")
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
    /// MacAdmins Python falls back to its pkg's download rather than waiting, because no check
    /// runs without it.
    static func action(
        for milestone: SetupProgress.Milestone, missing: Set<SetupProgress.Milestone>
    ) -> (Action?, [SetupProgress.Milestone]) {
        let waiting = prerequisites(milestone).filter { missing.contains($0) }
        switch milestone {
        case .checksRun:
            guard let command = pythonInstallCommand, waiting.isEmpty else {
                return (.download(pythonPkgURL), [])
            }
            return (.copyCommand(command), [])
        case .autopkg: return (.download(autopkgPkgURL), [])
        case .commandLineTools: return (.copyCommand(commandLineToolsCommand), [])
        case .osquery:
            return waiting.isEmpty ? (.copyCommand(osqueryCommand), []) : (nil, waiting)
        case .sofa:
            return waiting.isEmpty ? (.copyCommand(extensionCommand), []) : (nil, waiting)
        }
    }

    /// How a step's pkg installs, while its action is a download. AutoPkg's release pkg is
    /// unsigned, so it installs from Terminal after a SHA-256 check. MacAdmins Python's is signed,
    /// and installing it from Terminal avoids Installer.app's Rosetta 2 prompt.
    static func notes(for milestone: SetupProgress.Milestone, action: Action?) -> [String] {
        guard case .download = action else { return [] }
        let downloads = localized("""
            Download it, then paste the command. It expects the pkg in Downloads and says so if \
            it is not there.
            """)
        switch milestone {
        case .autopkg:
            return [
                localized("""
                    AutoPkg's release pkg is unsigned, so it installs from Terminal after a \
                    SHA-256 check.
                    """),
                downloads,
            ]
        case .checksRun:
            return [
                localized("""
                    Its pkg is signed by Mac Admins Open Source, and the command checks that \
                    before it installs.
                    """),
                localized("""
                    Installing from Terminal avoids the Rosetta 2 prompt that opening the pkg \
                    shows, which the Python it installs doesn't need.
                    """),
                downloads,
            ]
        case .commandLineTools, .osquery, .sofa: return []
        }
    }

    /// A command as the menu's row shows it: a downloaded pkg's by its summary, since the whole
    /// line is wider than any menu, and any other as itself.
    static func shown(_ command: String) -> String {
        guard let name = downloadedPkg(command) else { return command }
        return localized("check and install ~/Downloads/\(name)")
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
                milestone: milestone, line: line, isPresent: false, hint: hint,
                notes: notes(for: milestone, action: action), action: action,
                followUp: followUp(action),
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
        case .download(let url): openURL(url)
        case .copyCommand(let command): copy(command)
        }
    }
}

/// A `SetupSteps.Action` as an `NSMenuItem.representedObject`, which wants a class.
final class SetupActionBox: NSObject {
    let action: SetupSteps.Action
    init(_ action: SetupSteps.Action) { self.action = action }
}
