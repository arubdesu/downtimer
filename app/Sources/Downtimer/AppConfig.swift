import Foundation

/// The app's four knobs: `IconOrientation`, `IconSize`, `IndicatorPalette` and `SidebarEmoji`, and the
/// Resolutions window's choices, `ResolutionsHideQuiet`, `ResolutionsHideOptional`,
/// `ResolutionsExpert` and `ResolutionsHiddenLights`, which the window writes as well as reads
/// (`ResolutionDisplay`). Two more
/// settings it reads live beside what uses them - `PythonPath` in `DaemonLocator` below and
/// `StatusPath` in `StatusStore` - and everything else it needs comes from status.json.
///
/// Orientation and palette resolve in the daemon's order: the com.github.arubdesu.downtimer
/// preference domain first, then config.json, then the built-in default. `IconSize` and
/// `SidebarEmoji` are the app's alone and are read from the domain only. The app's bundle identifier *is* that domain,
/// so UserDefaults.standard reads it directly and CFPreferences merges any managed (MDM) layer
/// on top for free.
struct AppConfig {
    /// Horizontal by default: the menubar is landscape, so a row of three fits where a column
    /// of three has to shrink each square to stay inside the 22pt bar.
    static let defaultOrientation: IconOrientation = .horizontal
    static let orientationPreferenceKey = "IconOrientation"

    /// Regular by default: 5pt squares, as the icon has always been drawn. `larger` is for
    /// whoever finds 5pt too small to read; decision *A larger icon keeps three squares in the
    /// 22pt bar, touching when stacked* has its geometry. App-only, so config.json has no key.
    static let defaultIconSize: IconSize = .regular
    static let iconSizePreferenceKey = "IconSize"

    /// Color-vision-safe by default. The shapes show the verdict on their own, so this only
    /// decides which hues reinforce them; `traffic` restores green and red for anyone who
    /// prefers the familiar pairing and can read it.
    static let defaultPalette: IndicatorPalette = .accessible
    static let palettePreferenceKey = "IndicatorPalette"

    /// Friendly faces on the Resolution window's category buttons. On by default: the emoji is
    /// decoration over a label that already states the verdict, so turning it off loses nothing
    /// but the warmth.
    static let defaultSidebarEmoji = true
    static let sidebarEmojiPreferenceKey = "SidebarEmoji"

    /// The Resolutions window's *Hide*: categories with no outline leave the sidebar. Off by default, so a first open shows everything there is.
    static let defaultHidesQuiet = false
    static let hidesQuietPreferenceKey = "ResolutionsHideQuiet"

    /// *Hide Optional*, the same button with Option held: also takes away every finding no light
    /// waits on (▫) and the categories left with none. On by default, so the window opens on what
    /// the lights are failing for: optional work is the Side Quests window's, and *Show All*
    /// lists it here too.
    static let defaultHidesOptional = true
    static let hidesOptionalPreferenceKey = "ResolutionsHideOptional"

    /// The Resolutions window's light switches (T48): the light keys whose switch is off, as an
    /// array of strings. Empty by default, so every light is shown; remembered across closing
    /// the window, which is why an off switch is drawn so it cannot be missed.
    static let hiddenLightsPreferenceKey = "ResolutionsHiddenLights"

    /// The Resolutions window's Expert switch. Off by default: findings `ExpertKnowledge` marks
    /// are hidden from the main window unless they block a light.
    static let defaultExpert = false
    static let expertPreferenceKey = "ResolutionsExpert"

    /// A Boolean preference from `defaults`, or `fallback` when the key is unset or not a Boolean.
    /// The title-bar choices are written back by the window, so they read through a
    /// `PreferenceStore` a test can replace, unlike the knobs `load()` reads from `.standard`.
    static func flag(_ key: String, default fallback: Bool, in defaults: PreferenceStore) -> Bool {
        (defaults.object(forKey: key) as? Bool) ?? fallback
    }

    var iconOrientation: IconOrientation = defaultOrientation
    var iconSize: IconSize = defaultIconSize
    var indicatorPalette: IndicatorPalette = defaultPalette
    var sidebarEmoji: Bool = defaultSidebarEmoji
    /// The lights switched off, whose work the windows leave out. Empty unless `load` read the
    /// Git light as off, so a test's `AppConfig()` filters nothing.
    var lightsOff: Set<String> = []

    static let configURL = StatusStore.supportDirectory.appendingPathComponent("config.json")

    /// The Git light is opt-in: off unless somebody turned it on, whatever is on disk. The
    /// daemon reads the same key through `dtconfig` (`git.enabled`) and skips the light while
    /// it is off. Resolved in the daemon's order: the preference domain, then config.json.
    static let gitLightPreferenceKey = "GitLightEnabled"
    static let defaultGitLightEnabled = false

    static func gitLightEnabled(
        defaults: PreferenceStore = AppIdentity.preferences, configURL: URL = configURL
    ) -> Bool {
        if let fromDomain = defaults.object(forKey: gitLightPreferenceKey) {
            return (fromDomain as? NSNumber)?.boolValue ?? defaultGitLightEnabled
        }
        guard let data = try? Data(contentsOf: configURL),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let git = root["git"] as? [String: Any],
              let enabled = git["enabled"] as? Bool
        else { return defaultGitLightEnabled }
        return enabled
    }

    /// The lights a full scan runs, in square order: all three with the Git light on, Apple and
    /// third-party with it off.
    static func enabledLights(gitEnabled: Bool) -> [String] {
        StatusStore.lightOrder.filter { gitEnabled || $0 != "git" }
    }

    /// The complement: the lights whose findings no window lists, as `dtconfig.lights_off`.
    static func lightsOff(gitEnabled: Bool) -> Set<String> {
        gitEnabled ? [] : ["git"]
    }

    static func load() -> AppConfig {
        var config = AppConfig()
        if let fromPreferences = orientationFromPreferences() {
            config.iconOrientation = fromPreferences
        } else if let fromJSON = orientationFromJSON() {
            config.iconOrientation = fromJSON
        }
        config.iconSize = iconSize(in: UserDefaults.standard)
        if UserDefaults.standard.object(forKey: sidebarEmojiPreferenceKey) != nil {
            config.sidebarEmoji = UserDefaults.standard.bool(forKey: sidebarEmojiPreferenceKey)
        }
        if let fromPreferences = paletteFromPreferences() {
            config.indicatorPalette = fromPreferences
        } else if let fromJSON = paletteFromJSON() {
            config.indicatorPalette = fromJSON
        }
        config.lightsOff = lightsOff(gitEnabled: gitLightEnabled())
        return config
    }

    /// The domain's `IconSize`, or the default when it is unset or names no size. Case is
    /// ignored, as orientation's and palette's are.
    static func iconSize(in defaults: PreferenceStore) -> IconSize {
        guard let raw = defaults.object(forKey: iconSizePreferenceKey) as? String else {
            return defaultIconSize
        }
        return IconSize(rawValue: raw.lowercased()) ?? defaultIconSize
    }

    private static func paletteFromPreferences() -> IndicatorPalette? {
        guard
            UserDefaults.standard.object(forKey: palettePreferenceKey) != nil,
            let raw = UserDefaults.standard.string(forKey: palettePreferenceKey)
        else {
            return nil
        }
        return IndicatorPalette(rawValue: raw.lowercased())
    }

    private static func paletteFromJSON() -> IndicatorPalette? {
        guard
            let data = try? Data(contentsOf: configURL),
            let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let raw = root["indicator_palette"] as? String
        else {
            return nil
        }
        return IndicatorPalette(rawValue: raw.lowercased())
    }

    /// `object(forKey:)` rather than `string(forKey:)` so an unset key is distinguishable from
    /// an empty one and can fall through to the JSON layer.
    private static func orientationFromPreferences() -> IconOrientation? {
        guard
            UserDefaults.standard.object(forKey: orientationPreferenceKey) != nil,
            let raw = UserDefaults.standard.string(forKey: orientationPreferenceKey)
        else {
            return nil
        }
        return IconOrientation(rawValue: raw.lowercased())
    }

    /// Which layer supplied the orientation, for the startup diagnostic line.
    static func source() -> String {
        if orientationFromPreferences() != nil { return "preferences(\(Bundle.main.bundleIdentifier ?? "?"))" }
        if orientationFromJSON() != nil { return "config.json" }
        return "built-in default"
    }

    private static func orientationFromJSON() -> IconOrientation? {
        guard
            let data = try? Data(contentsOf: configURL),
            let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
            let raw = root["icon_orientation"] as? String
        else {
            return nil
        }
        return IconOrientation(rawValue: raw.lowercased())
    }
}

/// Which of the two bundles this process is, and where the one that contains the daemon lives.
///
/// Check runs execute from `Contents/Helpers/Downtimer Checks.app`, a background-only app with
/// an identifier of its own, rather than from the main executable. Check mode registers with
/// Launch Services so Secretive can name the process that asked for an ssh key; registered under
/// the main identifier, every check process was *the* running Downtimer to Launch Services, and
/// `open Downtimer.app` sent its open event to a check blocked in its splay instead of launching
/// the menubar: `_LSOpenURLsWithCompletionHandler() failed with error -600`, measured
/// 2026-11-04 with `lsappinfo` listing pid 6969 `--run-checks --only thirdparty` as the app.
enum AppIdentity {
    static let mainBundleIdentifier = "com.github.arubdesu.downtimer"
    static let checksBundleIdentifier = "com.github.arubdesu.downtimer.checks"
    /// The check agents' `BundleProgram`, relative to the main bundle. `build.sh` assembles
    /// exactly this path, and a Python test checks the two and the plists share one value.
    static let checksBundleProgram =
        "Contents/Helpers/Downtimer Checks.app/Contents/MacOS/DowntimerChecks"

    static func isChecksHelper(bundleIdentifier: String?) -> Bool {
        bundleIdentifier == checksBundleIdentifier
    }

    static var isChecksHelper: Bool { isChecksHelper(bundleIdentifier: Bundle.main.bundleIdentifier) }

    /// The main bundle's `Contents/Resources`, which is where the daemon is, from either bundle.
    /// The helper sits at `Contents/Helpers/Downtimer Checks.app`, two levels below `Contents`.
    static func appResources(
        bundleIdentifier: String?, bundleURL: URL, resourceURL: URL?
    ) -> URL? {
        guard isChecksHelper(bundleIdentifier: bundleIdentifier) else { return resourceURL }
        return bundleURL.deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Resources")
    }

    static var appResources: URL? {
        appResources(
            bundleIdentifier: Bundle.main.bundleIdentifier, bundleURL: Bundle.main.bundleURL,
            resourceURL: Bundle.main.resourceURL
        )
    }

    /// The preference domain the settings live in. `UserDefaults.standard` is the running
    /// bundle's own domain, which for the helper is `….downtimer.checks` and contains nothing.
    static var preferences: UserDefaults {
        guard isChecksHelper else { return .standard }
        return UserDefaults(suiteName: mainBundleIdentifier) ?? .standard
    }
}

/// Finds the Python daemon and its interpreter so "Run all checks" works from a built .app
/// or a dev tree. The interpreter is the independently-signed managed_python3, matching what the
/// LaunchAgents use; if it is absent that is surfaced as an error rather than quietly falling
/// back to a different python, since the whole point is a known interpreter.
enum DaemonLocator {
    static let defaultPythonPath = "/usr/local/bin/managed_python3"
    static let pythonPreferenceKey = "PythonPath"

    /// Honors the same PythonPath preference the daemon reads.
    static func pythonPath() -> String {
        if let override = AppIdentity.preferences.string(forKey: pythonPreferenceKey),
           !override.isEmpty {
            return override
        }
        return defaultPythonPath
    }

    static func resolvePython() -> String? {
        let path = pythonPath()
        return FileManager.default.isExecutableFile(atPath: path) ? path : nil
    }

    /// resolutions.py, for the per-finding re-check path. Same two candidates as the daemon.
    static func resolveResolutions() -> String? {
        let candidates: [String?] = [
            AppIdentity.appResources?.appendingPathComponent("daemon/resolutions.py").path,
            StatusStore.supportDirectory.appendingPathComponent("daemon/resolutions.py").path,
        ]
        return candidates.compactMap { $0 }.first { FileManager.default.isReadableFile(atPath: $0) }
    }

    /// snoozes.py, which records a snooze the window asks for. Same two candidates.
    static func resolveSnoozes() -> String? {
        let candidates: [String?] = [
            AppIdentity.appResources?.appendingPathComponent("daemon/snoozes.py").path,
            StatusStore.supportDirectory.appendingPathComponent("daemon/snoozes.py").path,
        ]
        return candidates.compactMap { $0 }.first { FileManager.default.isReadableFile(atPath: $0) }
    }

    static func resolve() -> String? {
        let candidates: [String?] = [
            AppIdentity.appResources?.appendingPathComponent("daemon/downtimer.py").path,
            StatusStore.supportDirectory.appendingPathComponent("daemon/downtimer.py").path,
        ]
        return candidates.compactMap { $0 }.first { FileManager.default.isReadableFile(atPath: $0) }
    }

    /// dependencies.py, which is the preflight the Settings window re-runs after a path edit.
    /// Pointing somewhere new is only useful if you find out immediately whether it was
    /// accepted, and the daemon already owns both halves of that answer - the version floor and
    /// the signature pin - so the window asks it rather than reimplementing either.
    static func resolveDependencies() -> String? {
        let candidates: [String?] = [
            AppIdentity.appResources?.appendingPathComponent("daemon/dependencies.py").path,
            StatusStore.supportDirectory.appendingPathComponent("daemon/dependencies.py").path,
        ]
        return candidates.compactMap { $0 }.first { FileManager.default.isReadableFile(atPath: $0) }
    }
}
