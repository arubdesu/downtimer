import AppKit

/// What each of setup's five steps asks a person to do, for the status menu's *Setup* submenu and
/// Settings → Setup alike, under decision *Setup is five steps in the order each one can be done,
/// and each missing step has an action*.
///
/// A missing step gets an action: open a releases page in the browser, or copy a command to the
/// clipboard. AutoPkg's and MacAdmins Python's steps have two, the project's releases page, where
/// the person downloads the newest pkg, and then the command that installs the newest such pkg in
/// ~/Downloads. AutoPkg's command then adds the recipe repos whose recipes check AutoPkg and
/// MacAdmins Python, and its step is complete only once both are added: with AutoPkg present and
/// a repo missing, the row offers only that `repo-add`. Downtimer never downloads or installs
/// anything itself. The Command Line Tools come
/// first because their git is what AutoPkg's `repo-add` runs, and their install, from Apple's
/// software update feed, is the slowest. AutoPkg's and MacAdmins Python's steps need no earlier
/// step, so both are clickable from the start and can be done while the Command Line Tools
/// install. A step whose command needs an earlier step (osquery and the macadmins extension are
/// installed with AutoPkg, whose `repo-add` needs the Command Line Tools' git) gets no action
/// while that earlier step is missing, and says which one to add first. MacAdmins Python's
/// AutoPkg command, once `pythonInstallCommand` is set, is a third action on its row, disabled
/// in Settings → Setup and left out of the menu until AutoPkg and the Command Line Tools are
/// present.
///
/// The menu shows each missing step as its title, at most one short note, and its actions by
/// short labels, never a path or a command, so no row is wider than a menu. Settings → Setup
/// shows the probe's line, the longer hint and notes, and each command whole.
enum SetupSteps {
    enum Action: Hashable {
        /// A project's releases page, where the person downloads the newest pkg.
        case openPage(URL)
        case copyCommand(String)

        /// The Settings button's title.
        var title: String {
            switch self {
            case .openPage: return localized("Open Releases Page")
            case .copyCommand: return localized("Copy Command")
            }
        }

        /// The button's title for a moment after it was clicked.
        var doneTitle: String {
            switch self {
            case .openPage: return localized("Opened")
            case .copyCommand: return localized("Copied")
            }
        }

        /// The menu's row for the action: a short label, never the command, so the menu stays
        /// narrow.
        var menuTitle: String {
            switch self {
            case .openPage(let url):
                return localized("Open \(SetupSteps.project(url))'s Releases Page")
            case .copyCommand(SetupSteps.recipeReposCommand):
                return localized("Copy Recipe Repos Command")
            case .copyCommand(let command) where command.hasPrefix("autopkg "):
                return localized("Copy AutoPkg Install Command")
            case .copyCommand: return localized("Copy Install Command")
            }
        }

        /// The menu row once the action ran, as short as `menuTitle`.
        var menuConfirmation: String {
            switch self {
            case .openPage(let url):
                return localized("Opened \(SetupSteps.project(url))'s Releases Page")
            case .copyCommand: return localized("Copied: paste it into Terminal")
            }
        }

        /// Settings → Setup's status line once the action ran.
        var confirmation: String {
            switch self {
            case .openPage(let url):
                let name = SetupSteps.project(url)
                return localized("""
                    Opened \(name)'s releases page in your browser. Download the newest .pkg \
                    there.
                    """)
            case .copyCommand(SetupSteps.autopkgCommand):
                return localized("""
                    Copied the command that installs the newest autopkg-….pkg in Downloads, then \
                    adds its recipe repos. Paste it into Terminal once the download finishes.
                    """)
            case .copyCommand(let command) where SetupSteps.pkgPrefix(command) != nil:
                let prefix = SetupSteps.pkgPrefix(command) ?? ""
                return localized("""
                    Copied the command that installs the newest \(prefix)….pkg in Downloads. \
                    Paste it into Terminal once the download finishes.
                    """)
            case .copyCommand(let command):
                return localized("Copied \(command). Paste it into Terminal to run it.")
            }
        }
    }

    /// One step as a row: its title, the probe's line for it, whether it is present, what adding
    /// it unlocks or what has to come first, and its actions while it is missing.
    struct Row: Equatable {
        let milestone: SetupProgress.Milestone
        /// "1. Command Line Tools — for AutoPkg's recipe repos and the Git light": the menu's
        /// line for the step, with no path.
        var title: String { SetupSteps.title(milestone) }
        /// The probe's line, with where it looked: Settings → Setup only.
        let line: String
        let isPresent: Bool
        /// What adding it unlocks, with counts where the last run took them: Settings only.
        let hint: String
        /// How the step installs, a sentence per line, for Settings → Setup.
        var notes: [String] = []
        /// At most one short line under the title in the menu, nil for none.
        var menuNote: String? = nil
        /// What a person can do now, in the order the menu and the buttons show them: a
        /// releases page then the command that installs what was downloaded, or one command.
        let actions: [Action]
        /// An action Settings → Setup shows disabled after `actions` until `waitingOn` is
        /// present, and the menu leaves out: MacAdmins Python's AutoPkg command, once there is
        /// one.
        var waitingAction: Action? = nil
        /// The earlier steps still missing that this one's command needs.
        let waitingOn: [SetupProgress.Milestone]
        /// The first action, the one Settings runs when no action is named.
        var action: Action? { actions.first }
    }

    static let autopkgReleasesURL = URL(
        string: "https://github.com/autopkg/autopkg/releases/latest"
    )!
    static let pythonReleasesURL = URL(
        string: "https://github.com/macadmins/python/releases/latest"
    )!
    /// The release pkgs' file names up to their version: what the commands look for in
    /// ~/Downloads.
    static let autopkgPkgPrefix = "autopkg-"
    static let pythonPkgPrefix = "python_recommended_signed-"
    /// Adds the recipe repos whose recipes check AutoPkg and MacAdmins Python
    /// (`ToolProbe.setupRecipeRepos`). Run as the person, not with `sudo`, so the repos land in
    /// their own ~/Library/AutoPkg. Its git is the Command Line Tools'.
    static let recipeReposCommand =
        "autopkg repo-add " + ToolProbe.setupRecipeRepos.joined(separator: " ")
    /// Installs the newest AutoPkg pkg in ~/Downloads, then adds `recipeReposCommand`'s repos.
    /// Unpinned and unchecked for now: AutoPkg's pkg is unsigned, so nothing but the person
    /// choosing the file vouches for it.
    static let autopkgCommand = newestPkgCommand(autopkgPkgPrefix) + " && " + recipeReposCommand
    /// Installs the newest MacAdmins Python pkg in ~/Downloads, repackaged so it needs no Rosetta 2.
    ///
    /// The pkg's Distribution names no `hostArchitectures` (macadmins/python#85), so Installer.app
    /// asks for Rosetta 2 on Apple silicon, and on macOS 26 `installer` in Terminal refuses the
    /// pkg without it. On macOS 27 `installer` takes it as it is. The one component pkg inside has
    /// no Distribution, so it installs on both, and its Python runs natively. Flattening it drops
    /// the signature, so `spctl` checks the download first and stops the command unless Gatekeeper
    /// accepts it. In a subshell, so the person's Terminal stays in its own folder.
    static let pythonCommand = "(cd \"$(mktemp -d)\" && "
        + "pkg=\"$(ls -t ~/Downloads/\(pythonPkgPrefix)*.pkg | head -1)\" && "
        + "spctl --assess --type install \"$pkg\" && pkgutil --expand \"$pkg\" full && "
        + "pkgutil --flatten full/*.pkg python.pkg && sudo installer -pkg python.pkg -target /)"

    /// `sudo installer` on the newest `<prefix>*.pkg` in ~/Downloads. With none there, `ls` says
    /// so and `installer` stops on the empty path.
    static func newestPkgCommand(_ prefix: String) -> String {
        "sudo installer -pkg \"$(ls -t ~/Downloads/\(prefix)*.pkg | head -1)\" -target /"
    }

    /// The pkg prefix a newest-pkg command installs, nil for any other command.
    static func pkgPrefix(_ command: String) -> String? {
        switch command {
        case autopkgCommand: return autopkgPkgPrefix
        case pythonCommand: return pythonPkgPrefix
        default: return nil
        }
    }

    /// The project a releases page belongs to, as the menu names it.
    static func project(_ url: URL) -> String {
        switch url {
        case autopkgReleasesURL: return localized("AutoPkg")
        case pythonReleasesURL: return localized("MacAdmins Python")
        default: return url.host ?? url.absoluteString
        }
    }

    /// MacAdmins Python's AutoPkg `.install` command, nil until smithjw-recipes merges one that
    /// installs without the Rosetta 2 prompt (autopkg/smithjw-recipes#99), when it is
    /// "autopkg repo-add smithjw-recipes && autopkg run Mac_Admins_Python.install". Set it here
    /// and the MacAdmins Python row gets it as a third action after the releases page and
    /// `pythonCommand`, which stay, enabled once AutoPkg and the Command Line Tools are present.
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

    /// The step's numbered title for the menu: its place in setup's order, its name, and what it
    /// is for.
    static func title(_ milestone: SetupProgress.Milestone) -> String {
        let number = (SetupProgress.Milestone.allCases.firstIndex(of: milestone) ?? 0) + 1
        switch milestone {
        case .commandLineTools:
            return localized("""
                \(number). Command Line Tools — for AutoPkg's recipe repos and the Git light
                """)
        case .autopkg:
            return localized("\(number). AutoPkg — to check apps against their recipes")
        case .checksRun:
            return localized("\(number). MacAdmins Python — every check runs on it")
        case .osquery:
            return localized("\(number). osquery — for the Apple light and app usage")
        case .sofa:
            return localized("\(number). macadmins extension — to compare macOS with SOFA")
        }
    }

    /// The earlier steps a step's AutoPkg command runs on. AutoPkg's and MacAdmins Python's pkgs
    /// need none, so the Command Line Tools' install, the slowest step, never holds them up.
    static func prerequisites(_ milestone: SetupProgress.Milestone) -> [SetupProgress.Milestone] {
        switch milestone {
        case .osquery, .sofa, .checksRun: return [.commandLineTools, .autopkg]
        case .commandLineTools, .autopkg: return []
        }
    }

    /// The step's actions, the action it shows disabled, and the prerequisites still missing.
    /// MacAdmins Python always has its releases page and command, because no check runs without
    /// it, and `installCommand` after them, enabled only once nothing is missing.
    static func actions(
        for milestone: SetupProgress.Milestone, missing: Set<SetupProgress.Milestone>,
        installCommand: String? = pythonInstallCommand
    ) -> (actions: [Action], waitingAction: Action?, waitingOn: [SetupProgress.Milestone]) {
        let waiting = prerequisites(milestone).filter { missing.contains($0) }
        switch milestone {
        case .commandLineTools: return ([.copyCommand(commandLineToolsCommand)], nil, [])
        case .autopkg:
            return ([.openPage(autopkgReleasesURL), .copyCommand(autopkgCommand)], nil, [])
        case .checksRun:
            let pkg: [Action] = [.openPage(pythonReleasesURL), .copyCommand(pythonCommand)]
            guard let installCommand else { return (pkg, nil, []) }
            return waiting.isEmpty
                ? (pkg + [.copyCommand(installCommand)], nil, [])
                : (pkg, .copyCommand(installCommand), waiting)
        case .osquery:
            return waiting.isEmpty ? ([.copyCommand(osqueryCommand)], nil, []) : ([], nil, waiting)
        case .sofa:
            return waiting.isEmpty
                ? ([.copyCommand(extensionCommand)], nil, []) : ([], nil, waiting)
        }
    }

    /// How a missing step installs, for Settings → Setup.
    static func notes(for milestone: SetupProgress.Milestone) -> [String] {
        switch milestone {
        case .commandLineTools:
            return [localized("""
                The command opens Install Command Line Developer Tools, which can open behind \
                other windows: look for it in the Dock.
                """)]
        case .autopkg:
            return [
                localized("""
                    Download the newest autopkg-….pkg from the releases page, then paste the \
                    command into Terminal. It installs the newest one in Downloads, then adds \
                    the recipes and smithjw-recipes repos, whose recipes check AutoPkg and \
                    MacAdmins Python.
                    """),
                localized("""
                    AutoPkg's pkg is unsigned, so it installs from Terminal rather than from \
                    Finder.
                    """),
            ]
        case .checksRun:
            return [
                localized("""
                    Download the newest python_recommended_signed-….pkg from the releases page, \
                    then paste the command into Terminal. It installs the newest one in \
                    Downloads.
                    """),
                localized("""
                    The command checks that Apple notarized the pkg, then repackages it to \
                    install without Rosetta 2. Opening the pkg asks for Rosetta 2, which its \
                    Python doesn't need.
                    """),
            ]
        case .osquery, .sofa: return []
        }
    }

    /// The menu's one short line for a missing step, nil for none: what it waits on, or that it
    /// can be done while the Command Line Tools install.
    static func menuNote(
        for milestone: SetupProgress.Milestone, waitingOn: [SetupProgress.Milestone],
        toolsMissing: Bool
    ) -> String? {
        if !waitingOn.isEmpty, milestone == .osquery || milestone == .sofa {
            return waitingText(waitingOn)
        }
        switch milestone {
        case .commandLineTools: return localized("Its installer may open behind other windows")
        case .autopkg:
            return toolsMissing
                ? localized("Installs now, its recipe repos need the Command Line Tools") : nil
        case .checksRun:
            return toolsMissing ? localized("Can install while the Command Line Tools do") : nil
        case .osquery, .sofa: return nil
        }
    }

    /// The AutoPkg row when autopkg is present and a recipe repo Setup adds is not: only the
    /// `repo-add` command, which runs the Command Line Tools' git.
    static func recipeReposRow(missingRepos: [String], toolsMissing: Bool) -> Row {
        let names = missingRepos.joined(separator: ", ")
        var notes = [localized("""
            AutoPkg is installed. The command adds the recipe repos whose recipes check AutoPkg \
            and MacAdmins Python.
            """)]
        if toolsMissing {
            notes.append(localized("""
                autopkg repo-add runs the Command Line Tools' git: install them first, or it \
                fails.
                """))
        }
        return Row(
            milestone: .autopkg, line: "autopkg — recipe repos not added: \(names)",
            isPresent: false,
            hint: localized("Add the \(names) recipe repos to check AutoPkg and MacAdmins Python"),
            notes: notes,
            menuNote: toolsMissing
                ? localized("Its recipe repos need the Command Line Tools first")
                : localized("Its recipe repos are not added yet"),
            actions: [.copyCommand(recipeReposCommand)], waitingOn: []
        )
    }

    /// "Needs the Command Line Tools and AutoPkg first"
    static func waitingText(_ waiting: [SetupProgress.Milestone]) -> String {
        let names = waiting.map(name).joined(separator: " and ")
        return localized("Needs \(names) first")
    }

    /// Every measured step, in setup's order. A step not measured yet has no row. The Command
    /// Line Tools' row is the Git light's `git` finding when that light is on and its git is
    /// missing, because that finding already says why; otherwise it is the tools' own git.
    /// `installCommand` is `pythonInstallCommand`, a parameter so a test can set one.
    static func rows(
        probe: ToolProbe.Result, installCommand: String? = pythonInstallCommand
    ) -> [Row] {
        let segments = SetupProgress.state(probe: probe, gitEnabled: false, gitHasRun: false)
            .segments
        let git = probe.findings.first { $0.tool.name == "git" }
        let gitMissing = git.map { !$0.isPresent } ?? false
        // compactMap over each milestone and its segment: the row, or nil when not measured.
        let pairs = Array(zip(SetupProgress.Milestone.allCases, segments))
        // The steps whose tool is missing: AutoPkg with only its recipe repos missing is not,
        // because osquery's and the extension's commands add repos of their own.
        let missing = Set(pairs.filter { $0.1 == .empty }.map(\.0))
            .union(gitMissing ? [.commandLineTools] : [])
            .subtracting(probe.recipeReposMissing ? [.autopkg] : [])
        return pairs.compactMap { milestone, segment -> Row? in
            let line: String
            let present: Bool
            var hint: String
            if let toolName = milestone.toolName {
                guard let finding = probe.findings.first(where: { $0.tool.name == toolName })
                else { return nil }
                if milestone == .autopkg, probe.recipeReposMissing {
                    return recipeReposRow(
                        missingRepos: probe.missingRecipeRepos,
                        toolsMissing: missing.contains(.commandLineTools)
                    )
                }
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
                hint = localized("""
                    Install the Command Line Tools: their git lets AutoPkg add recipe repos and \
                    runs the Git light
                    """)
            }
            guard !present else {
                return Row(
                    milestone: milestone, line: line, isPresent: true, hint: hint, actions: [],
                    waitingOn: []
                )
            }
            var (actions, waitingAction, waiting) = Self.actions(
                for: milestone, missing: missing, installCommand: installCommand
            )
            var notes = notes(for: milestone)
            var menuNote = menuNote(
                for: milestone, waitingOn: waiting,
                toolsMissing: missing.contains(.commandLineTools)
            )
            // A `git` that is missing while the tools' git exists is a path set on the
            // Dependencies tab, which installing the tools again does not change.
            if milestone == .commandLineTools, segment == .filled {
                actions = []
                notes = []
                hint += localized(". Its path is set on the Dependencies tab")
                menuNote = localized("Its path is set on the Dependencies tab")
            }
            return Row(
                milestone: milestone, line: line, isPresent: false, hint: hint, notes: notes,
                menuNote: menuNote, actions: actions, waitingAction: waitingAction,
                waitingOn: waiting
            )
        }
    }

    /// The action chosen last, kept only while its step is still missing: once the step is
    /// present its *Copied …* or *Opened …* line has nothing left to say.
    static func stillPending(_ performed: Action?, rows: [Row]) -> Action? {
        guard let performed else { return nil }
        let pending = rows.filter { !$0.isPresent }.contains {
            $0.actions.contains(performed) || $0.waitingAction == performed
        }
        return pending ? performed : nil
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
        case .openPage(let url): openURL(url)
        case .copyCommand(let command): copy(command)
        }
    }
}

/// A `SetupSteps.Action` as an `NSMenuItem.representedObject`, which wants a class.
final class SetupActionBox: NSObject {
    let action: SetupSteps.Action
    init(_ action: SetupSteps.Action) { self.action = action }
}
