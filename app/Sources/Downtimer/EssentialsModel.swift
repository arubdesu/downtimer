import Foundation

/// Settings → Setup → Advanced → Essentials settings: the `EssentialsSettings` switch.
///
/// The values it selects live in one place, the daemon's `dtconfig.ESSENTIALS_SETTINGS`. The app
/// learns which keys that table fixes from `dependencies.json`'s `essentials_keys` rather than
/// keeping a copy: a mirrored table would be a second list to keep in step. The switch counts
/// them for its line, refuses to turn on while a profile forces one of them, and the controls
/// for a fixed key (`fixes(_:defaults:keys:configURL:)`) are disabled while it is on.
///
/// On unless set false, in the daemon's order: the preference domain, then config.json's
/// `essentials_settings`, then on. A new Mac starts with Essentials, and turning it off honors
/// every key as set.
@MainActor
final class EssentialsModel: ObservableObject {
    nonisolated static let preferenceKey = "EssentialsSettings"
    /// `dtconfig.FALLBACK_DEFAULTS["essentials_settings"]`; `test_config_layers` compares them.
    nonisolated static let defaultOn = true

    /// Whether Essentials is selected, read on every reload. Shown even while disabled, so a
    /// value somebody set with `defaults write` is not hidden.
    @Published private(set) var isOn = defaultOn
    /// The keys the daemon's table fixes; nil when the daemon did not say.
    @Published private(set) var keys: [String]?
    private let defaults: PreferenceStore
    private let configURL: URL

    init(defaults: PreferenceStore, keys: [String]?, configURL: URL = AppConfig.configURL) {
        self.defaults = defaults
        self.configURL = configURL
        reload(keys: keys)
    }

    func reload(keys: [String]?) {
        self.keys = keys
        isOn = Self.isSelected(defaults: defaults, configURL: configURL)
    }

    /// The domain's Boolean, else config.json's `essentials_settings`, else on.
    nonisolated static func isSelected(defaults: PreferenceStore, configURL: URL) -> Bool {
        if let fromDomain = defaults.object(forKey: preferenceKey) {
            return (fromDomain as? NSNumber)?.boolValue ?? defaultOn
        }
        if case .loaded(let root) = ConfigFile.load(from: configURL),
           let fromConfig = root["essentials_settings"] as? Bool {
            return fromConfig
        }
        return defaultOn
    }

    /// Whether Essentials fixes `key` now: selected, the daemon's table names it, and no profile
    /// forces it, since a forced value is kept over Essentials. False while the daemon has not
    /// said which keys it fixes, because nothing measured says this one is.
    nonisolated static func fixes(
        _ key: String, defaults: PreferenceStore, keys: [String]?,
        configURL: URL = AppConfig.configURL
    ) -> Bool {
        guard keys?.contains(key) == true, !defaults.objectIsForced(forKey: key) else {
            return false
        }
        return isSelected(defaults: defaults, configURL: configURL)
    }

    /// The line a control for a fixed key shows in place of its own explanation.
    nonisolated static let fixedNote = "Essentials settings fix this. Turn them off in Settings "
        + "→ Setup → Advanced to change it."

    /// A key a configuration profile forces: writing it would succeed and change nothing.
    var isManaged: Bool { defaults.objectIsForced(forKey: Self.preferenceKey) }

    /// How many settings the table fixes; nil when the daemon did not say.
    var valueCount: Int? { keys?.count }

    /// Whether there is anything to turn on: the daemon said its table fixes keys.
    var definesValues: Bool { (valueCount ?? 0) > 0 }

    /// The fixed keys a profile forces, in the table's order. While any is, turning Essentials
    /// on is refused: the profile's value would win, so the switch would claim a fix it is not
    /// making.
    var conflicts: [String] { (keys ?? []).filter { defaults.objectIsForced(forKey: $0) } }

    /// Whether the switch takes a click. Turning off is always allowed where the key is not
    /// managed; turning on needs values to apply and no profile forcing one of them.
    var isEnabled: Bool { !isManaged && (isOn || (definesValues && conflicts.isEmpty)) }

    /// The one line under the switch, saying why it is disabled when it is.
    var note: String {
        if isManaged {
            return "Managed by profile."
        }
        guard let count = valueCount else {
            return isOn
                ? "On. The daemon has not said which settings it fixes yet; run the checks to "
                    + "publish it."
                : "The daemon has not said which settings Essentials fixes, so this cannot be "
                    + "turned on yet. Run the checks to publish it."
        }
        if count == 0 {
            return isOn
                ? "Selected, but the essentials values are not decided yet, so nothing changes."
                : "The essentials values are not decided yet, so this cannot be turned on."
        }
        let managed = conflicts.joined(separator: ", ")
        guard isOn else {
            return conflicts.isEmpty
                ? localized("Fixes \(count) settings in place; a value a profile manages is kept.")
                : "A profile manages \(managed), which Essentials fixes, so it cannot be turned on."
        }
        let line = localized("Fixes \(count) settings in place; a value a profile manages is kept.")
        return conflicts.isEmpty ? line : line + " Kept: \(managed)."
    }

    /// Writes the switch as a Boolean either way: on is the default, and config.json may say off.
    func set(_ on: Bool) {
        guard !isManaged, !on || (definesValues && conflicts.isEmpty) else { return }
        defaults.set(on, forKey: Self.preferenceKey)
        isOn = on
    }
}
