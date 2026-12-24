import AppKit
import CoreServices

/// Which application *Open in Terminal* hands a checkout to (T11).
///
/// In order: the `TerminalBundleIdentifier` preference when an installed application answers to
/// it, then the Mac's default terminal, then Apple's Terminal. The default terminal is the Launch
/// Services handler in the Shell role for `public.unix-executable`, which is what iTerm2's *Make
/// iTerm2 Default Term* sets and what it reads back with the same call
/// (`sources/System/iTermLaunchServices.m`). A Mac nobody changed answers `com.apple.terminal`.
///
/// Whichever app it is, the folder is handed over through Launch Services
/// (`NSWorkspace.open(_:withApplicationAt:configuration:)`), never an Apple Event, so the button
/// should raise no Automation prompt; that is measured in release testing, not yet.
enum TerminalChoice {
    static let preferenceKey = "TerminalBundleIdentifier"
    /// Today's terminal and the last fallback.
    static let fallbackBundleIdentifier = "com.apple.Terminal"
    static let shellContentType = "public.unix-executable"

    /// Why the chosen terminal was chosen, for the log and the Settings field.
    enum Basis: Equatable {
        case preference
        case systemDefault
        case fallback
    }

    struct Choice: Equatable {
        let bundleIdentifier: String
        /// Nil only when not even Terminal is installed; the button then reveals in Finder.
        let url: URL?
        let basis: Basis
    }

    /// Everything the choice reads, so a test decides it without Launch Services or a domain.
    struct Lookup {
        var preferred: () -> String? = {
            AppIdentity.preferences.string(forKey: TerminalChoice.preferenceKey)
        }
        var systemDefault: () -> String? = TerminalChoice.systemDefaultShellHandler
        var locate: (String) -> URL? = {
            NSWorkspace.shared.urlForApplication(withBundleIdentifier: $0)
        }
    }

    static func resolve(_ lookup: Lookup = Lookup()) -> Choice {
        let preferred = (lookup.preferred() ?? "").trimmingCharacters(in: .whitespaces)
        if !preferred.isEmpty, let url = lookup.locate(preferred) {
            return Choice(bundleIdentifier: preferred, url: url, basis: .preference)
        }
        if let handler = lookup.systemDefault(), !handler.isEmpty, let url = lookup.locate(handler) {
            return Choice(bundleIdentifier: handler, url: url, basis: .systemDefault)
        }
        return Choice(
            bundleIdentifier: fallbackBundleIdentifier, url: lookup.locate(fallbackBundleIdentifier),
            basis: .fallback
        )
    }

    /// The Shell-role handler for `public.unix-executable`, or nil when Launch Services names
    /// none. Deprecated since macOS 12 with no replacement that takes a role, and the call iTerm2
    /// itself still makes to read the same setting.
    static func systemDefaultShellHandler() -> String? {
        LSCopyDefaultRoleHandlerForContentType(shellContentType as CFString, .shell)?
            .takeRetainedValue() as String?
    }
}
