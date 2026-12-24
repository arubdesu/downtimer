import XCTest

@testable import Downtimer

/// Settings → All Settings (T10): every setting by light with its key and layer, never writing a
/// managed or Essentials-fixed key, checking what it can before writing and saying when it did
/// not. `tests/test_settings_catalog.py` holds the catalog to `dtconfig.PREFERENCE_KEY_MAP`.
@MainActor
final class AllSettingsModelTests: XCTestCase {
    private var defaults = LayoutPreferences()
    private let nowhere = URL(fileURLWithPath: "/nonexistent/config.json")
    private var announced: [String] = []

    override func setUp() {
        super.setUp()
        defaults = LayoutPreferences()
        announced = []
    }

    private func model(
        configURL: URL? = nil,
        essentialsKeys: [String]? = [],
        installed: [String: URL] = [:],
        executables: Set<String> = [],
        teams: [String: [String]]? = nil,
        walked: [String]? = nil,
        defaultTerminal: String? = nil,
        changed: @escaping @MainActor () -> Void = {}
    ) -> AllSettingsModel {
        AllSettingsModel(environment: AllSettingsModel.Environment(
            defaults: defaults, configURL: configURL ?? nowhere,
            essentialsKeys: { essentialsKeys }, applicationURL: { installed[$0] },
            isExecutableFile: { executables.contains($0) }, signingTeams: { _ in teams },
            walkedRepoNames: { walked }, defaultTerminal: { defaultTerminal },
            announce: { [weak self] in self?.announced.append($0) }, changed: changed
        ))
    }

    private func entry(_ key: String) -> SettingEntry {
        guard let found = SettingsCatalog.entry(key) else {
            XCTFail("\(key) is not in the catalog")
            return SettingsCatalog.entries[0]
        }
        return found
    }

    func testEveryKeyIsInTheCatalogOnce() {
        let keys = SettingsCatalog.entries.map(\.key)
        XCTAssertEqual(keys.count, Set(keys).count, "a key is listed twice")
    }

    func testTheLookDefaultsAreTheAppsOwn() {
        XCTAssertEqual(entry("IndicatorPalette").defaultValue, .text(AppConfig.defaultPalette.rawValue))
        XCTAssertEqual(entry("SidebarEmoji").defaultValue, .flag(AppConfig.defaultSidebarEmoji))
        XCTAssertEqual(
            entry("IconOrientation").defaultValue, .text(AppConfig.defaultOrientation.rawValue)
        )
        XCTAssertEqual(entry("FootprintMenuEnabled").defaultValue, .flag(FootprintMenu.defaultEnabled))
        XCTAssertEqual(entry(TerminalChoice.preferenceKey).presentation, .field)
    }

    /// The line under each field names the key and the layer, in the daemon's order.
    func testTheKeyLineNamesTheLayerTheValueCameFrom() throws {
        let directory = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let config = directory.appendingPathComponent("config.json")
        try Data(#"{"git": {"dirty_grace_days": 3}}"#.utf8).write(to: config)
        let grace = entry("GitDirtyGraceDays")

        let fromDefault = model()
        XCTAssertEqual(fromDefault.keyLine(grace), "GitDirtyGraceDays  ·  From: built-in default")
        XCTAssertEqual(fromDefault.value(of: grace), .number(7))

        let fromConfig = model(configURL: config)
        XCTAssertEqual(fromConfig.keyLine(grace), "GitDirtyGraceDays  ·  From: config.json")
        XCTAssertEqual(fromConfig.value(of: grace), .number(3))

        defaults.values["GitDirtyGraceDays"] = 10
        let fromDomain = model(configURL: config)
        XCTAssertEqual(
            fromDomain.keyLine(grace), "GitDirtyGraceDays  ·  From: set in Settings or with defaults"
        )
        XCTAssertEqual(fromDomain.value(of: grace), .number(10))

        defaults.forced = ["GitDirtyGraceDays"]
        let fromProfile = model(configURL: config, essentialsKeys: ["GitDirtyGraceDays"])
        XCTAssertEqual(fromProfile.keyLine(grace), "GitDirtyGraceDays  ·  From: managed by profile")

        defaults.forced = []
        let fromEssentials = model(configURL: config, essentialsKeys: ["GitDirtyGraceDays"])
        XCTAssertEqual(
            fromEssentials.keyLine(grace), "GitDirtyGraceDays  ·  From: fixed by Essentials settings"
        )
        XCTAssertEqual(fromEssentials.value(of: grace), .number(7), "Essentials lays the default")
    }

    /// A value a profile manages is drawn and never written, by any of the field's actions.
    func testAManagedValueIsShownAndNeverWritten() {
        defaults.values["GitDirtyGraceDays"] = 30
        defaults.values["GitFetchFirst"] = true
        defaults.forced = ["GitDirtyGraceDays", "GitFetchFirst"]
        var told = 0
        let model = model(changed: { told += 1 })
        let grace = entry("GitDirtyGraceDays")
        let fetch = entry("GitFetchFirst")
        XCTAssertFalse(model.isEditable(grace))
        XCTAssertFalse(model.isEditable(fetch))
        XCTAssertEqual(model.value(of: grace), .number(30), "shown")
        XCTAssertEqual(model.lockReason(grace), "Managed by a configuration profile, so it is not "
            + "editable here.")
        model.drafts["GitDirtyGraceDays"] = "1"
        model.commit(grace)
        model.useDefault(grace)
        model.setFlag(fetch, false)
        XCTAssertEqual(defaults.values["GitDirtyGraceDays"] as? Int, 30)
        XCTAssertEqual(defaults.values["GitFetchFirst"] as? Bool, true)
        XCTAssertEqual(told, 0, "nothing was written, so nothing was announced")
        XCTAssertFalse(model.canUseDefault(grace))
    }

    /// A key Essentials fixes is disabled with Essentials' reason, as the nvm mirror is.
    func testAKeyEssentialsFixesIsDisabledWithTheReason() {
        let model = model(essentialsKeys: ["GitFetchFirst"])
        let fetch = entry("GitFetchFirst")
        XCTAssertFalse(model.isEditable(fetch))
        XCTAssertEqual(model.lockReason(fetch), EssentialsModel.fixedNote)
        model.setFlag(fetch, true)
        XCTAssertNil(defaults.values["GitFetchFirst"])
        defaults.values[EssentialsModel.preferenceKey] = false
        model.reload()
        XCTAssertTrue(model.isEditable(fetch), "Essentials off honors every key as set")
    }

    func testANumberIsCheckedAgainstItsRangeBeforeItIsWritten() {
        let model = model()
        let grace = entry("GitDirtyGraceDays")
        model.drafts[grace.key] = "99999"
        model.commit(grace)
        XCTAssertNil(defaults.values[grace.key])
        XCTAssertEqual(model.outcomes[grace.key], "Not saved: 99999 is outside 0 to 3650.")
        model.drafts[grace.key] = "seven"
        model.commit(grace)
        XCTAssertNil(defaults.values[grace.key])
        model.drafts[grace.key] = " 14 "
        model.commit(grace)
        XCTAssertEqual(defaults.values[grace.key] as? Int, 14)
        XCTAssertEqual(model.checkLine(grace), "Checked before saving: a whole number from 0 to 3650.")
        model.useDefault(grace)
        XCTAssertNil(defaults.values[grace.key], "Use Default removes the key")
    }

    /// Nothing to check: written as typed, and every line about it says it was not verified.
    func testAValueWithNothingToCheckIsWrittenAsTypedAndSaysSo() {
        let model = model()
        let remotes = entry("GitOwnRemotes")
        XCTAssertEqual(model.checkLine(remotes), AllSettingsModel.notVerified)
        model.drafts[remotes.key] = "github.com/example\n\n  gitlab.example.com  "
        model.commit(remotes)
        XCTAssertEqual(defaults.values[remotes.key] as? [String], ["github.com/example", "gitlab.example.com"])
        XCTAssertTrue(model.outcomes[remotes.key]?.hasSuffix(AllSettingsModel.notVerified) == true)
        model.drafts[remotes.key] = ""
        model.commit(remotes)
        XCTAssertNil(defaults.values[remotes.key], "an empty list equal to the default removes it")
    }

    func testTeamIDsAreCheckedAndShownWithTheAppsEachSigned() {
        let model = model(teams: ["ABCDE12345": ["Builder.app", "Tool.app"]])
        let teams = entry("AutopkgInHouseTeamIDs")
        model.drafts[teams.key] = "abcde12345"
        model.commit(teams)
        XCTAssertNil(defaults.values[teams.key], "lowercase is not a team ID")
        model.drafts[teams.key] = "ABCDE12345\nZZZZZ99999"
        model.commit(teams)
        XCTAssertEqual(defaults.values[teams.key] as? [String], ["ABCDE12345", "ZZZZZ99999"])
        XCTAssertEqual(model.findings(teams), [
            "ABCDE12345: Builder.app, Tool.app.",
            "ZZZZZ99999: signed no app the last third-party check read.",
        ])
        let unrecorded = self.model(teams: nil)
        XCTAssertEqual(unrecorded.findings(teams).count, 1)
        XCTAssertTrue(unrecorded.findings(teams)[0].hasPrefix("No record"))
    }

    func testExecutedReposAreComparedWithTheReposTheGitCheckWalked() {
        defaults.values["GitExecutedRepos"] = ["tfenv", "Missing-One"]
        let model = model(walked: ["TFENV", "osquery"])
        XCTAssertEqual(
            model.findings(entry("GitExecutedRepos")),
            ["The last Git check walked no repository named Missing-One."]
        )
    }

    func testAURLAndACountryAreCheckedForTheirShape() {
        let model = model()
        let feed = entry("SofaFeedURL")
        model.drafts[feed.key] = "sofa.example.com/feed.json"
        model.commit(feed)
        XCTAssertNil(defaults.values[feed.key])
        model.drafts[feed.key] = "https://sofa.example.com/feed.json"
        model.commit(feed)
        XCTAssertEqual(defaults.values[feed.key] as? String, "https://sofa.example.com/feed.json")
        let beta = entry("SofaBetaFeedURL")
        model.drafts[beta.key] = ""
        model.commit(beta)
        XCTAssertEqual(defaults.values[beta.key] as? String, "", "empty turns the beta feed off")
        let country = entry("MacAppStoreCountry")
        model.drafts[country.key] = "GB"
        model.commit(country)
        XCTAssertEqual(defaults.values[country.key] as? String, "gb")
        model.drafts[country.key] = "gbr"
        model.commit(country)
        XCTAssertEqual(defaults.values[country.key] as? String, "gb")
    }

    /// The look settings write at once and tell the app, which repaints the squares and sidebar.
    func testTheLookSettingsWriteAtOnceAndTellTheApp() {
        var told = 0
        let model = model(changed: { told += 1 })
        model.choose(entry("IndicatorPalette"), "traffic")
        XCTAssertEqual(defaults.values[AppConfig.palettePreferenceKey] as? String, "traffic")
        model.choose(entry("IndicatorPalette"), "chartreuse")
        XCTAssertEqual(defaults.values[AppConfig.palettePreferenceKey] as? String, "traffic")
        model.setFlag(entry("SidebarEmoji"), false)
        XCTAssertEqual(defaults.values[AppConfig.sidebarEmojiPreferenceKey] as? Bool, false)
        model.choose(entry(AppConfig.iconSizePreferenceKey), "larger")
        XCTAssertEqual(defaults.values[AppConfig.iconSizePreferenceKey] as? String, "larger")
        model.choose(entry(AppConfig.iconSizePreferenceKey), "huge")
        XCTAssertEqual(defaults.values[AppConfig.iconSizePreferenceKey] as? String, "larger")
        XCTAssertEqual(told, 3)
    }

    /// `IconSize` is app-only: no config.json path, its choices are exactly the sizes the icon
    /// draws, it sits beside the orientation picker, and what the field writes is what the
    /// app reads back when it repaints.
    func testTheIconSizeFieldWritesWhatTheIconReads() {
        let field = entry(AppConfig.iconSizePreferenceKey)
        XCTAssertNil(field.path, "app-only: config.json has no icon size")
        XCTAssertEqual(field.kind, .choice(IconSize.allCases.map(\.rawValue)))
        XCTAssertEqual(field.defaultValue, .text(AppConfig.defaultIconSize.rawValue))
        XCTAssertEqual(field.presentation, .field)
        let look = SettingsCatalog.app.map(\.key)
        XCTAssertEqual(
            look.firstIndex(of: "IconSize"), look.firstIndex(of: "IconOrientation").map { $0 + 1 },
            "the size field follows the orientation picker"
        )
        XCTAssertEqual(AppConfig.iconSize(in: defaults), .regular, "unset is regular")
        model().choose(field, "larger")
        XCTAssertEqual(AppConfig.iconSize(in: defaults), .larger)
        defaults.values[AppConfig.iconSizePreferenceKey] = "LARGER"
        XCTAssertEqual(AppConfig.iconSize(in: defaults), .larger, "case is ignored")
        defaults.values[AppConfig.iconSizePreferenceKey] = "huge"
        XCTAssertEqual(AppConfig.iconSize(in: defaults), .regular, "an unknown size is regular")
    }

    func testTheTerminalFieldRefusesAnAppThatIsNotInstalled() {
        let iterm = URL(fileURLWithPath: "/Applications/iTerm.app")
        let terminal = URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app")
        let model = model(
            installed: ["com.googlecode.iterm2": iterm, "com.apple.Terminal": terminal]
        )
        let field = entry(TerminalChoice.preferenceKey)
        model.drafts[field.key] = "com.mitchellh.ghostty"
        model.commit(field)
        XCTAssertNil(defaults.values[field.key])
        XCTAssertEqual(model.outcomes[field.key], "Not saved: no installed app answers to "
            + "com.mitchellh.ghostty.")
        XCTAssertEqual(model.findings(field), ["Open in Terminal opens Terminal (com.apple.Terminal)."])
        model.drafts[field.key] = "com.googlecode.iterm2"
        model.commit(field)
        XCTAssertEqual(defaults.values[field.key] as? String, "com.googlecode.iterm2")
        XCTAssertEqual(model.findings(field), ["Open in Terminal opens iTerm (com.googlecode.iterm2)."])
        // Uninstalled since it was saved: the field says so and names what opens instead.
        defaults.values[field.key] = "com.example.gone"
        XCTAssertEqual(model.findings(field), [
            "No installed app answers to com.example.gone.",
            "Open in Terminal opens Terminal (com.apple.Terminal).",
        ])
    }

    /// AutoPkgr installed adds a note and locks nothing: only a profile locks a field.
    func testAnAutoPkgCompanionAddsANoteAndLocksNothing() {
        let autopkgr = URL(fileURLWithPath: "/Applications/AutoPkgr.app")
        let without = model()
        XCTAssertNil(without.companionNote, "downtimer needs neither app")
        let with = model(installed: ["com.lindegroup.AutoPkgr": autopkgr])
        XCTAssertEqual(with.installedCompanions, ["AutoPkgr"])
        let note = try? XCTUnwrap(with.companionNote)
        XCTAssertTrue(note?.contains("com.github.autopkg") == true, note ?? "")
        XCTAssertTrue(note?.contains("Nothing here is locked") == true, note ?? "")
        for field in SettingsCatalog.entries where field.presentation == .field {
            XCTAssertEqual(with.isEditable(field), without.isEditable(field), field.key)
            XCTAssertTrue(with.isEditable(field), field.key)
        }
        let both = model(installed: [
            "com.lindegroup.AutoPkgr": autopkgr,
            "com.grahamrpugh.AutoPkg-Wizard": URL(fileURLWithPath: "/Applications/AutoPkg Wizard.app"),
        ])
        XCTAssertEqual(both.installedCompanions, ["AutoPkgr", "AutoPkg Wizard"])
    }

    /// AutoPkg's first two settings and the cooldown's three have fields; the rest are listed by
    /// key under Advanced.
    func testAutoPkgsTwoFieldsAndTheRestByKey() {
        let thirdParty = SettingsCatalog.entries.filter { $0.light == .thirdParty }
        XCTAssertEqual(
            thirdParty.filter { $0.presentation == .field }.map(\.key),
            [
                "AutopkgInHouseTeamIDs", "AutopkgMountDiskImagesForVersions", "AutopkgCooldown",
                "AutopkgScannerReportPath", "AutopkgScannerEndsCooldown",
            ]
        )
        for listed in thirdParty where listed.group == "Advanced" {
            XCTAssertEqual(listed.presentation, .listed(SettingsCatalog.listedByKey), listed.key)
        }
    }
}

/// *Open in Terminal*'s terminal (T11): the preference, then the Mac's default, then Terminal.
final class TerminalChoiceTests: XCTestCase {
    private let iterm = URL(fileURLWithPath: "/Applications/iTerm.app")
    private let terminal = URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app")

    private func resolve(
        preferred: String?, systemDefault: String?, installed: [String: URL]
    ) -> TerminalChoice.Choice {
        TerminalChoice.resolve(TerminalChoice.Lookup(
            preferred: { preferred }, systemDefault: { systemDefault }, locate: { installed[$0] }
        ))
    }

    func testThePreferenceWinsWhenItsAppIsInstalled() {
        let choice = resolve(
            preferred: "com.googlecode.iterm2", systemDefault: "com.apple.terminal",
            installed: ["com.googlecode.iterm2": iterm, "com.apple.terminal": terminal]
        )
        XCTAssertEqual(choice, TerminalChoice.Choice(
            bundleIdentifier: "com.googlecode.iterm2", url: iterm, basis: .preference
        ))
    }

    func testTheMacsDefaultTerminalIsUsedWithoutAPreference() {
        let choice = resolve(
            preferred: nil, systemDefault: "com.googlecode.iterm2",
            installed: ["com.googlecode.iterm2": iterm, "com.apple.Terminal": terminal]
        )
        XCTAssertEqual(choice.basis, .systemDefault)
        XCTAssertEqual(choice.url, iterm)
    }

    /// Neither a preference nor a default that resolves: Terminal, as before T11.
    func testTheLookupFallsBackToTerminal() {
        for (preferred, systemDefault) in [
            (String?.none, String?.none), ("com.example.gone", nil), (nil, "com.example.gone"),
            ("", ""),
        ] {
            let choice = resolve(
                preferred: preferred, systemDefault: systemDefault,
                installed: ["com.apple.Terminal": terminal]
            )
            XCTAssertEqual(choice, TerminalChoice.Choice(
                bundleIdentifier: "com.apple.Terminal", url: terminal, basis: .fallback
            ), "\(String(describing: preferred)), \(String(describing: systemDefault))")
        }
        XCTAssertNil(resolve(preferred: nil, systemDefault: nil, installed: [:]).url)
        XCTAssertEqual(RepoRowButton.terminalBundleIdentifier, TerminalChoice.fallbackBundleIdentifier)
    }
}
