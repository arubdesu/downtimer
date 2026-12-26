import Foundation

/// The app's own look at the tools the daemon needs, taken at launch and on every refresh.
///
/// The daemon's preflight (`dependencies.py`) is the authority on whether a tool is usable: it
/// checks the signature pin and the version floor. It cannot answer when `managed_python3` is
/// missing, because then no daemon runs at all, and a fresh install has nothing to read. So the
/// app answers the narrower question itself - is each tool where the daemon would look for it -
/// and draws the setup triangle while any is not. It checks presence and the interpreter's
/// version, never a signature: a tool present here and refused by its pin still fails its light
/// under `dependency_unusable`, which is the daemon's answer and the one the lights show.
///
/// The paths are `dependencies.DEPENDENCIES`' paths. `tests/test_classification.py` parses
/// `tools` below and compares each name, default path, preference key and light with the
/// Python list, so a tool moved on one side and not the other fails the suite.
enum ToolProbe {
    struct Tool: Equatable {
        let name: String
        let defaultPath: String
        let preferenceKey: String
        /// `required_by` in the Python list: a light key, or the interpreter's own phrase.
        let requiredBy: String
        /// `preferred_path` in the Python list: probed instead of `defaultPath` whenever a file
        /// exists there and no preference names a path. Nil for a tool with one default.
        let preferredPath: String?
        /// What adding this tool unlocks, for the menu's quiet hint when no count was measured.
        /// `Result.hint(for:)` says it with the measured count when the last run took one.
        let unlocks: String

        init(
            name: String, defaultPath: String, preferenceKey: String, requiredBy: String,
            preferredPath: String? = nil, unlocks: String
        ) {
            self.name = name
            self.defaultPath = defaultPath
            self.preferenceKey = preferenceKey
            self.requiredBy = requiredBy
            self.preferredPath = preferredPath
            self.unlocks = unlocks
        }
    }

    static let pythonRequiredBy = "the daemon itself"

    // In the Python list's order, which is setup's (`SetupProgress.Milestone`). The parser in
    // test_git_light_opt_in reads each `Tool(` call's first four arguments, so keep them in this
    // order.
    static let tools: [Tool] = [
        Tool(
            name: "git", defaultPath: "/usr/bin/git",
            preferenceKey: "GitPath", requiredBy: "git",
            preferredPath: ToolProbe.commandLineToolsGit,
            unlocks: "Install the Command Line Tools to run the Git light"
        ),
        Tool(
            name: "autopkg", defaultPath: "/usr/local/bin/autopkg",
            preferenceKey: "AutopkgPath", requiredBy: "thirdparty",
            unlocks: "Add AutoPkg to check more apps against their recipes"
        ),
        Tool(
            name: "managed_python3", defaultPath: "/usr/local/bin/managed_python3",
            preferenceKey: "PythonPath", requiredBy: "the daemon itself",
            unlocks: "Add MacAdmins Python 3.15 or newer: no check runs without it"
        ),
        Tool(
            name: "osqueryi", defaultPath: "/usr/local/bin/osqueryi",
            preferenceKey: "OsqueryiPath", requiredBy: "apple",
            unlocks: "Add osquery to compare macOS with SOFA's release feed"
        ),
        Tool(
            name: "macadmins_extension",
            defaultPath: "/opt/osquery-extensions/macadmins_extension.ext",
            preferenceKey: "MacadminsExtensionPath", requiredBy: "apple",
            unlocks: "Add the macadmins osquery extension to read SOFA's release feed"
        ),
    ]

    /// The interpreter version that counts as full power. The daemon's own floor is lower
    /// (`dependencies.py`, 3.14.5) and is what decides whether it runs; this one decides only
    /// whether the app calls setup complete.
    static let fullPowerPythonMinimum = "3.15"

    /// Apple's git from the Command Line Tools: the Setup bar's first milestone, and git's
    /// preferred path (`dependencies.COMMAND_LINE_TOOLS_GIT`). Checked by the file existing and
    /// never run: AutoPkg's `repo-add` falls back to the `/usr/bin/git` stub without it, and the
    /// stub raises the install dialog.
    static let commandLineToolsGit = "/Library/Developer/CommandLineTools/usr/bin/git"

    /// `would_add_detail` keys the hints read. `test_git_light_opt_in` compares them with the
    /// keys `checks_autopkg.coverage_without_autopkg` writes, so a kind renamed on one side
    /// alone fails the suite instead of every hint quietly losing its number.
    enum WouldAddKind: String, CaseIterable {
        case apps = "apps"
        case cliTools = "cli_tools"
        case packages = "packages"
    }

    /// Tool name to `would_add_detail`, from every light's `coverage` in status.json. Holds only
    /// counts a run took: a tool or kind absent here is unknown, and its hint keeps its wording
    /// without a number rather than saying 0.
    typealias WouldAdd = [String: [String: Int]]

    /// The measured would-add counts in `status`, merged per tool across lights: osqueryi has a
    /// gap on both, and only light 3's is counted.
    static func wouldAdd(from status: Status?) -> WouldAdd {
        var counts: WouldAdd = [:]
        for gap in (status?.lights ?? []).flatMap({ $0.coverage ?? [] }) {
            // A merge: a kind one light counted is kept when another light's gap lacks it.
            counts[gap.tool, default: [:]].merge(gap.wouldAddDetail ?? [:]) { first, _ in first }
        }
        return counts
    }

    /// `/usr/bin` stubs that raise the Command Line Tools install dialog when run without them.
    /// Nothing here executes one before `commandLineTools` has confirmed the tools exist.
    static let shims: Set<String> = ["/usr/bin/git", "/usr/bin/python3"]

    /// The recipe repos Setup adds with AutoPkg, each the one whose recipes check a tool Setup
    /// installs: `recipes` has AutoPkg's own, `smithjw-recipes` MacAdmins Python's. The AutoPkg
    /// step is complete only once both are added.
    static let setupRecipeRepos = ["recipes", "smithjw-recipes"]
    /// The tool each of `setupRecipeRepos` checks, for Settings → Dependencies' reminder.
    static let recipeRepoFor = ["autopkg": "recipes", "managed_python3": "smithjw-recipes"]
    static let autopkgDomain = "com.github.autopkg"
    static let recipeRepoPrefix = "com.github.autopkg."
    static let xcodeSelect = "/usr/bin/xcode-select"

    enum Presence: Equatable {
        case present(version: String?)
        case missing(reason: String)
    }

    struct Finding: Equatable {
        let tool: Tool
        let path: String
        let presence: Presence

        var isPresent: Bool {
            if case .present = presence { return true }
            return false
        }

        /// One line for the menu and the Setup tab: the tool, then where or why.
        var line: String {
            switch presence {
            case .present(let version):
                return "\(tool.name) — \(path)" + (version.map { ", version \($0)" } ?? "")
            case .missing(let reason):
                return "\(tool.name) — \(reason)"
            }
        }
    }

    struct Result: Equatable {
        let findings: [Finding]
        /// Whether `commandLineToolsGit` exists; nil before the first probe.
        var commandLineToolsGit: Bool?
        /// The last run's measured counts, read when the probe was taken.
        var wouldAdd: WouldAdd = [:]
        /// `setupRecipeRepos` AutoPkg cannot search yet, in that order; empty before the first
        /// probe.
        var missingRecipeRepos: [String] = []
        var missing: [Finding] { findings.filter { !$0.isPresent } }
        /// True when autopkg is present and a recipe repo Setup adds is not: its step is not
        /// complete, and its row offers only `autopkg repo-add`.
        var recipeReposMissing: Bool {
            let autopkg = findings.first { $0.tool.name == "autopkg" }
            return (autopkg?.isPresent ?? false) && !missingRecipeRepos.isEmpty
        }
        /// True when `managed_python3` is not where the daemon looks, so no check runs at all.
        /// An interpreter below `fullPowerPythonMinimum` is missing to setup and still runs the
        /// checks, so it is not this.
        var interpreterMissing: Bool {
            guard let python = findings.first(where: { $0.tool.requiredBy == pythonRequiredBy }),
                  case .missing(let reason) = python.presence
            else { return false }
            return reason.hasPrefix("not found")
        }
        /// True while anything the enabled lights need is absent: the menu's *Setup* row.
        var setupIncomplete: Bool { !missing.isEmpty || recipeReposMissing }

        /// The minimum a person is encouraged to finish: the interpreter every check runs under,
        /// and AutoPkg, which the third-party light's recipe checks need. osquery and the
        /// macadmins extension refine a light without being the minimum, so they are named in
        /// the *Setup* row and never raise the triangle.
        static let minimumTools: Set<String> = ["managed_python3", "autopkg"]

        /// The menubar triangle's condition, the glossary's definition: with the Git light off,
        /// a minimum tool is missing; with it on, git itself is unusable, since a working Git
        /// light owns the middle position. Missing tools are always listed in the *Setup* row.
        func drawsTriangle(gitEnabled: Bool) -> Bool {
            let names = Set(missing.map(\.tool.name))
            return gitEnabled ? names.contains("git") : !names.isDisjoint(with: Self.minimumTools)
        }

        /// The hint for a light's submenu: what adding its missing tools unlocks.
        func hints(forLight light: String) -> [String] {
            missing.filter { $0.tool.requiredBy == light }.map { hint(for: $0.tool) }
        }

        /// A measured count of what `kind` the tool would add, or nil when the last run did not
        /// count it or counted none. Zero is nil too: "0 more apps" is no reason to install it.
        func count(_ kind: WouldAddKind, for tool: String) -> Int? {
            wouldAdd[tool]?[kind.rawValue].flatMap { $0 > 0 ? $0 : nil }
        }

        /// The tool's hint, with the last run's count where it took one and `unlocks` otherwise.
        func hint(for tool: Tool) -> String {
            switch tool.name {
            case "autopkg":
                // compactMap: each counted kind as its phrase, the first one saying "more".
                let parts = [WouldAddKind.apps, .cliTools, .packages].compactMap { kind in
                    count(kind, for: tool.name).map { (kind, $0) }
                }.enumerated().map { index, counted in
                    ToolProbe.phrase(counted.0, counted.1, more: index == 0)
                }
                guard !parts.isEmpty else { return tool.unlocks }
                let list = parts.count == 1 ? parts[0]
                    : parts.dropLast().joined(separator: ", ") + " and " + parts[parts.count - 1]
                return localized("Add AutoPkg to check \(list) against their recipes")
            case "osqueryi":
                guard let apps = count(.apps, for: tool.name) else { return tool.unlocks }
                return localized("""
                    Add osquery to compare macOS with SOFA's release feed and read when \
                    \(apps) apps were last used
                    """)
            default:
                return tool.unlocks
            }
        }

        static let unprobed = Result(findings: [])
    }

    /// "12 more apps", "21 CLI tools": one counted kind, as the AutoPkg hint lists it.
    static func phrase(_ kind: WouldAddKind, _ count: Int, more: Bool) -> String {
        switch (kind, more) {
        case (.apps, true): return localized("\(count) more apps")
        case (.apps, false): return localized("\(count) apps")
        case (.cliTools, true): return localized("\(count) more CLI tools")
        case (.cliTools, false): return localized("\(count) CLI tools")
        case (.packages, true): return localized("\(count) more packages")
        case (.packages, false): return localized("\(count) packages")
        }
    }

    /// Everything the probe reaches outside itself, so a test runs it on fixture paths.
    struct Environment {
        /// The configured path for a tool, or nil for its default.
        var override: (Tool) -> String? = ToolProbe.configuredPath
        var fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
        var resolveSymlinks: (String) -> String = {
            URL(fileURLWithPath: $0).resolvingSymlinksInPath().path
        }
        var readPlist: (String) -> [String: Any]? = {
            NSDictionary(contentsOfFile: $0) as? [String: Any]
        }
        /// Runs argv and returns its exit status and combined output, nil when it could not start.
        var run: ([String]) -> (status: Int32, output: String)? = ToolProbe.runProcess
        /// The last run's measured counts. status.json is read by the menu on every refresh too;
        /// asked here so the three places that show a hint get the same numbers.
        var wouldAdd: () -> WouldAdd = {
            ToolProbe.wouldAdd(from: try? StatusStore.load().get())
        }
        /// A key of AutoPkg's preference domain, user layer: `RECIPE_REPOS` or
        /// `RECIPE_SEARCH_DIRS`, as `resolution_model.read_autopkg_preferences` reads them.
        var autopkgPreference: (String) -> Any? = ToolProbe.readAutopkgPreference
    }

    /// Probes every tool the enabled lights need: all but `git` always, and `git` when the Git
    /// light is on.
    static func probe(gitEnabled: Bool, environment: Environment = Environment()) -> Result {
        var developerDirectory: String??  // Asked once per probe, and only if a shim needs it.
        func commandLineTools() -> String? {
            if let asked = developerDirectory { return asked }
            let found = Self.commandLineTools(environment)
            developerDirectory = .some(found)
            return found
        }
        let wanted = tools.filter { gitEnabled || $0.requiredBy != "git" }
        // A map from each wanted tool to its finding.
        let findings = wanted.map { tool -> Finding in
            let path = environment.override(tool).flatMap { $0.isEmpty ? nil : $0 }
                ?? defaultPath(of: tool, environment)
            return Finding(
                tool: tool, path: path,
                presence: presence(of: tool, at: path, environment, commandLineTools)
            )
        }
        let added = addedRecipeRepos(environment)
        return Result(
            findings: findings,
            commandLineToolsGit: environment.fileExists(commandLineToolsGit),
            wouldAdd: environment.wouldAdd(),
            missingRecipeRepos: setupRecipeRepos.filter { !added.contains($0) }
        )
    }

    /// `resolutions.added_recipe_repos`: the lower-cased name, `com.github.autopkg.` stripped,
    /// of every `RECIPE_REPOS` key and `RECIPE_SEARCH_DIRS` entry that has the prefix and exists
    /// on disk, because a preference naming a directory that is gone is no repo to search.
    static func addedRecipeRepos(_ environment: Environment) -> Set<String> {
        let repos = (environment.autopkgPreference("RECIPE_REPOS") as? [String: Any]) ?? [:]
        let dirs = (environment.autopkgPreference("RECIPE_SEARCH_DIRS") as? [String]) ?? []
        var added: Set<String> = []
        for candidate in Array(repos.keys) + dirs {
            let path = (candidate as NSString).expandingTildeInPath
            let base = (path as NSString).lastPathComponent
            guard base.hasPrefix(recipeRepoPrefix), environment.fileExists(path) else { continue }
            added.insert(String(base.dropFirst(recipeRepoPrefix.count)).lowercased())
        }
        return added
    }

    /// The user layer of AutoPkg's domain, synchronized first so a `repo-add` another process
    /// just wrote is read rather than this process's cached copy.
    static func readAutopkgPreference(_ key: String) -> Any? {
        let domain = autopkgDomain as CFString
        CFPreferencesSynchronize(domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost)
        return CFPreferencesCopyValue(
            key as CFString, domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost
        )
    }

    /// `dependencies.default_path`: the preferred path when a file exists there, else the
    /// declared default. A file test, so nothing is run.
    static func defaultPath(of tool: Tool, _ environment: Environment) -> String {
        guard let preferred = tool.preferredPath, environment.fileExists(preferred) else {
            return tool.defaultPath
        }
        return preferred
    }

    private static func presence(
        of tool: Tool, at path: String, _ environment: Environment,
        _ commandLineTools: () -> String?
    ) -> Presence {
        if shims.contains(path) {
            // The stub exists whether or not the tools do, so its presence says nothing.
            guard let developer = commandLineTools() else {
                return .missing(reason: "the Command Line Tools are not installed")
            }
            let real = developer + path
            guard environment.fileExists(real) else {
                return .missing(reason: "not found in \(developer)")
            }
        } else if !environment.fileExists(path) {
            return .missing(reason: "not found at \(path)")
        }
        guard tool.requiredBy == pythonRequiredBy else { return .present(version: nil) }
        guard let version = pythonVersion(at: path, environment) else {
            return .missing(reason: "version could not be read at \(path)")
        }
        guard !isBelow(version, fullPowerPythonMinimum) else {
            return .missing(
                reason: "version \(version) is below \(fullPowerPythonMinimum), at \(path)"
            )
        }
        return .present(version: version)
    }

    /// The developer directory `xcode-select -p` names, when it exists. `xcode-select` itself is
    /// not a stub: it answers without raising the install dialog whether or not the tools exist.
    static func commandLineTools(_ environment: Environment) -> String? {
        guard let answer = environment.run([xcodeSelect, "-p"]), answer.status == 0 else {
            return nil
        }
        let directory = answer.output.trimmingCharacters(in: .whitespacesAndNewlines)
        return !directory.isEmpty && environment.fileExists(directory) ? directory : nil
    }

    /// Read without running the interpreter where the install says it: MacAdmins Python's
    /// `managed_python3` links into `Python.app`, whose `Info.plist` states the version, and the
    /// framework directory names it again. Run with `-V` only when neither does, and never a stub
    /// without the Command Line Tools behind it.
    static func pythonVersion(
        at path: String, _ environment: Environment
    ) -> String? {
        let resolved = environment.resolveSymlinks(path)
        if let range = resolved.range(of: "/Contents/MacOS/") {
            let plist = String(resolved[..<range.lowerBound]) + "/Contents/Info.plist"
            if let version = environment.readPlist(plist)?["CFBundleShortVersionString"] as? String,
               leadingVersion(in: version) != nil {
                return leadingVersion(in: version)
            }
        }
        if let range = resolved.range(of: #"/Versions/\d+\.\d+/"#, options: .regularExpression) {
            return leadingVersion(in: String(resolved[range]))
        }
        // A stub reaches here only after `presence` found the real tool behind it.
        guard let answer = environment.run([path, "-V"]), answer.status == 0 else { return nil }
        return leadingVersion(in: answer.output)
    }

    static func leadingVersion(in text: String) -> String? {
        guard let range = text.range(of: #"\d+(\.\d+)+"#, options: .regularExpression) else {
            return nil
        }
        return String(text[range])
    }

    /// Numeric, component by component, with a missing component read as 0.
    static func isBelow(_ found: String, _ minimum: String) -> Bool {
        // compactMap: each dot-separated component as an integer, a non-number dropped.
        let have = found.split(separator: ".").compactMap { Int($0) }
        let need = minimum.split(separator: ".").compactMap { Int($0) }
        for index in 0..<max(have.count, need.count) {
            let left = index < have.count ? have[index] : 0
            let right = index < need.count ? need[index] : 0
            if left != right { return left < right }
        }
        return false
    }

    /// The daemon's order for a tool path: the preference domain, then config.json's
    /// `tool_paths`, tilde-expanded as `dependencies.resolve_path` expands it.
    static func configuredPath(_ tool: Tool) -> String? {
        if let fromDomain = AppIdentity.preferences.string(forKey: tool.preferenceKey),
           !fromDomain.isEmpty {
            return (fromDomain as NSString).expandingTildeInPath
        }
        guard let data = try? Data(contentsOf: AppConfig.configURL),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let paths = root["tool_paths"] as? [String: Any],
              let fromJSON = paths[tool.name] as? String, !fromJSON.isEmpty
        else { return nil }
        return (fromJSON as NSString).expandingTildeInPath
    }

    static func runProcess(_ argv: [String]) -> (status: Int32, output: String)? {
        guard let executable = argv.first else { return nil }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = Array(argv.dropFirst())
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = pipe
        do {
            try process.run()
        } catch {
            return nil
        }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, String(decoding: data, as: UTF8.self))
    }
}
