import Foundation

/// Which part of Settings → All Settings a setting is drawn under, in the menubar's order, then
/// the settings every light shares, then the app's own.
enum SettingLight: String, CaseIterable {
    case apple
    case git
    case thirdParty
    case everyLight
    case app

    var heading: String {
        switch self {
        case .apple: return localized("Apple light")
        case .git: return localized("Git light")
        case .thirdParty: return localized("Third-party light (AutoPkg)")
        case .everyLight: return localized("Every light")
        case .app: return localized("This app")
        }
    }
}

/// What kind of value a setting holds, which decides its control.
enum SettingKind: Equatable {
    case toggle
    /// On, off, or unset, where unset defers to a choice the daemon makes (`DegradedChecks`).
    case optionalToggle
    case integer(ClosedRange<Int>)
    case decimal(ClosedRange<Double>)
    case text
    case choice([String])
    /// A list, one entry per line in its field.
    case list
}

/// What a field checks before it writes. The line under the field says which, so a value written
/// as typed never looks as if it had been checked.
enum SettingCheck: Equatable {
    /// Nothing meaningful to check: written as typed, and the field says it was not verified.
    case none
    /// A number inside the kind's range.
    case range
    /// One of the kind's choices.
    case choice
    /// An http or https address. The address is not fetched: no verifier answers for a feed.
    case url
    /// Two letters, the App Store lookup's country.
    case countryCode
    /// An executable file that exists. Offered in a command, never run.
    case executableFile
    /// Ten-character team IDs, each shown with the apps the last third-party check read that
    /// the team signed.
    case teamIDs
    /// Repository folder names, each shown with whether the last Git check walked one.
    case walkedRepos
    /// A bundle identifier an installed application answers to.
    case installedApplication
    /// The tab that writes the setting checks it there.
    case elsewhere
}

/// Whether the setting has a field here, is written on another tab, or is listed by key only.
enum SettingPresentation: Equatable {
    case field
    /// The tab that writes it, as a person finds it: "Settings → Dependencies".
    case elsewhere(String)
    /// No field: the key, its value and where it came from, and why there is no field.
    case listed(String)
}

/// A setting's value as one layer holds it, compared across layers and drawn in the window.
enum SettingValue: Equatable {
    case flag(Bool)
    case number(Double)
    case text(String)
    case list([String])
    /// No value: an optional setting nobody set, or a tool path whose default the daemon owns.
    case unset

    var display: String {
        switch self {
        case .flag(let on): return on ? "on" : "off"
        case .number(let number):
            return number.rounded() == number ? String(Int(number)) : String(number)
        case .text(let text): return text.isEmpty ? "(empty)" : text
        case .list(let entries): return entries.isEmpty ? "(none)" : entries.joined(separator: ", ")
        case .unset: return "(not set)"
        }
    }

    /// What a text field shows for this value: a list one entry per line.
    var draft: String {
        switch self {
        case .list(let entries): return entries.joined(separator: "\n")
        case .text(let text): return text
        case .number, .flag: return display
        case .unset: return ""
        }
    }
}

/// One setting: its preference key, where it is drawn, how it is read and checked.
struct SettingEntry: Equatable {
    let key: String
    let light: SettingLight
    /// What the setting changes, the heading it sits under inside its light.
    let group: String
    /// Where config.json holds it, which is `dtconfig.PREFERENCE_KEY_MAP`'s path for a daemon
    /// key; nil for a key only the preference domain holds.
    let path: [String]?
    let kind: SettingKind
    /// `dtconfig.FALLBACK_DEFAULTS`' value, compared by `tests/test_settings_catalog.py`, or the
    /// app's own default for an app-only key.
    let defaultValue: SettingValue
    let presentation: SettingPresentation
    let check: SettingCheck
    let title: String
}

/// Every setting a person may change, each once: `tests/test_settings_catalog.py` fails when a
/// key in `dtconfig.PREFERENCE_KEY_MAP` is missing here, appears twice, or has a path or default
/// that differs from the daemon's. Decision *The Settings window writes only what the daemon can
/// verify before it is written* has the rules for what gets a field.
///
/// The entries are written one argument per label so that test can read them with a pattern:
/// keep `key:`, `path:` and `defaultValue:` literal.
enum SettingsCatalog {
    static let domain = AppIdentity.mainBundleIdentifier

    /// Why the AutoPkg keys under *Advanced* have no field: the operator chose fields for the two
    /// this Mac sets first (review 04), and the rest by key.
    static let listedByKey = "No field yet: set with defaults write."

    static let entries: [SettingEntry] = apple + git + thirdParty + everyLight + app

    static func entry(_ key: String) -> SettingEntry? { entries.first { $0.key == key } }

    private static let dependencies = "Settings → Dependencies"
    private static let setup = "Settings → Setup → Advanced"
    private static let repositories = "Settings → Repositories"
    private static let managedPackages = "Settings → Managed Packages"

    static let apple: [SettingEntry] = [
        SettingEntry(
            key: "SofaFeedURL", light: .apple, group: "Release data",
            path: ["apple", "sofa_feed_url"], kind: .text,
            defaultValue: .text("https://sofafeed.macadmins.io/v1/macos_data_feed.json"),
            presentation: .field, check: .url,
            title: "SOFA release feed the Apple light compares this Mac with"
        ),
        SettingEntry(
            key: "SofaBetaFeedURL", light: .apple, group: "Release data",
            path: ["apple", "beta_feed_url"], kind: .text,
            defaultValue: .text("https://sofa.macadmins.io/resources/apple_beta_feed.json"),
            presentation: .field, check: .url,
            title: "SOFA beta feed for a pre-release build; empty turns it off"
        ),
        SettingEntry(
            key: "ScanSoftwareUpdate", light: .apple, group: "Release data",
            path: ["apple", "scan_softwareupdate"], kind: .toggle,
            defaultValue: .flag(true), presentation: .field, check: .none,
            title: "Ask softwareupdate what it offers"
        ),
        SettingEntry(
            key: "AppleConfigDataGraceDays", light: .apple, group: "Release data",
            path: ["apple", "config_data_grace_days"], kind: .integer(0...365),
            defaultValue: .number(7), presentation: .field, check: .range,
            title: "Days XProtect data may lag Apple's before the light fails"
        ),
        SettingEntry(
            key: "MacAppStoreCountry", light: .apple, group: "Mac App Store",
            path: ["apple", "mac_app_store_country"], kind: .text,
            defaultValue: .text("us"), presentation: .field, check: .countryCode,
            title: "App Store country the lookup asks"
        ),
        SettingEntry(
            key: "MacAppStoreGraceDays", light: .apple, group: "Mac App Store",
            path: ["apple", "mac_app_store_grace_days"], kind: .integer(0...365),
            defaultValue: .number(1), presentation: .field, check: .range,
            title: "Days an App Store app may trail a release before it blocks the light"
        ),
        SettingEntry(
            key: "MacAppStoreUnresolvedFails", light: .apple, group: "Mac App Store",
            path: ["apple", "mac_app_store_unresolved_fails"], kind: .toggle,
            defaultValue: .flag(false), presentation: .field, check: .none,
            title: "An app the App Store lookup cannot find fails the light"
        ),
        SettingEntry(
            key: "OsqueryiPath", light: .apple, group: "Tools",
            path: ["tool_paths", "osqueryi"], kind: .text,
            defaultValue: .unset, presentation: .elsewhere(dependencies), check: .elsewhere,
            title: "osqueryi"
        ),
        SettingEntry(
            key: "MacadminsExtensionPath", light: .apple, group: "Tools",
            path: ["tool_paths", "macadmins_extension"], kind: .text,
            defaultValue: .unset, presentation: .elsewhere(dependencies), check: .elsewhere,
            title: "The macadmins osquery extension"
        ),
    ]

    static let git: [SettingEntry] = [
        SettingEntry(
            key: "GitLightEnabled", light: .git, group: "Where it looks",
            path: ["git", "enabled"], kind: .toggle,
            defaultValue: .flag(false), presentation: .elsewhere(setup), check: .elsewhere,
            title: "Check Git repositories"
        ),
        SettingEntry(
            key: "GitRoots", light: .git, group: "Where it looks",
            path: ["git", "roots"], kind: .list,
            defaultValue: .list(["~/Documents/GitHub", "~/Library/AutoPkg/RecipeRepos"]),
            presentation: .elsewhere(setup), check: .elsewhere,
            title: "Where repositories live"
        ),
        SettingEntry(
            key: "GitIgnoreRepos", light: .git, group: "Where it looks",
            path: ["git", "ignore_repos"], kind: .list,
            defaultValue: .list([]), presentation: .elsewhere(repositories), check: .elsewhere,
            title: "Parked repositories (the Check column)"
        ),
        SettingEntry(
            key: "GitPath", light: .git, group: "Where it looks",
            path: ["tool_paths", "git"], kind: .text,
            defaultValue: .unset, presentation: .elsewhere(dependencies), check: .elsewhere,
            title: "git"
        ),
        SettingEntry(
            key: "GitExecutedRepos", light: .git, group: "Which repositories are yours",
            path: ["git", "executed_repos"], kind: .list,
            defaultValue: .list([]), presentation: .field, check: .walkedRepos,
            title: "Repositories whose checkout runs, by folder name: behind upstream fails the "
                + "light for these"
        ),
        SettingEntry(
            key: "GitOwnRemotes", light: .git, group: "Which repositories are yours",
            path: ["git", "own_remotes"], kind: .list,
            defaultValue: .list([]), presentation: .field, check: .none,
            title: "Remotes you can push to: hosts, host/org, or any part of a remote URL"
        ),
        SettingEntry(
            key: "GitOwnCommitStaleDays", light: .git, group: "Which repositories are yours",
            path: ["git", "own_commit_stale_days"], kind: .integer(1...36_500),
            defaultValue: .number(365), presentation: .field, check: .range,
            title: "Days since your last commit before a checkout stops counting as yours"
        ),
        SettingEntry(
            key: "GitReferenceCloneFloorMB", light: .git, group: "Which repositories are yours",
            path: ["git", "reference_clone_floor_mb"], kind: .integer(0...1_000_000),
            defaultValue: .number(200), presentation: .field, check: .range,
            title: "Pack size in MB past which a reference clone is mentioned"
        ),
        SettingEntry(
            key: "GitAskUpstream", light: .git, group: "Asking remotes",
            path: ["git", "ask_upstream"], kind: .toggle,
            defaultValue: .flag(true), presentation: .field, check: .none,
            title: "Scheduled checks ask every repository's upstream with git ls-remote"
        ),
        SettingEntry(
            key: "GitFetchFirst", light: .git, group: "Asking remotes",
            path: ["git", "fetch_first"], kind: .toggle,
            defaultValue: .flag(false), presentation: .field, check: .none,
            title: "Fetch every repository before inspecting it"
        ),
        SettingEntry(
            key: "GitRemoteTipTTLHours", light: .git, group: "Asking remotes",
            path: ["git", "remote_tip_ttl_hours"], kind: .integer(0...8_760),
            defaultValue: .number(12), presentation: .field, check: .range,
            title: "Hours a remote's answer is trusted before it is asked again; 0 asks none"
        ),
        SettingEntry(
            key: "GitProjectRemotes", light: .git, group: "Asking remotes",
            path: ["git", "project_remotes"], kind: .list,
            defaultValue: .list(["upstream"]), presentation: .field, check: .none,
            title: "Remote names that mean the project a checkout is a fork of"
        ),
        SettingEntry(
            key: "GitAskForkParent", light: .git, group: "Asking remotes",
            path: ["git", "ask_fork_parent"], kind: .toggle,
            defaultValue: .flag(true), presentation: .field, check: .none,
            title: "Ask GitHub, anonymously, how far a fork trails its parent"
        ),
        SettingEntry(
            key: "GitSSHMultiplex", light: .git, group: "Asking remotes",
            path: ["git", "ssh_multiplex"], kind: .toggle,
            defaultValue: .flag(true), presentation: .elsewhere(setup), check: .elsewhere,
            title: "Share one SSH login per host during a check"
        ),
        SettingEntry(
            key: "GitOverrideRepoHelpers", light: .git, group: "Asking remotes",
            path: ["git", "override_repo_helpers"], kind: .list,
            defaultValue: .list([]), presentation: .elsewhere(repositories), check: .elsewhere,
            title: "Repositories asked without their own login helpers (the YOLO column)"
        ),
        SettingEntry(
            key: "GitUpstreamSkipRepos", light: .git, group: "Asking remotes",
            path: ["git", "upstream_skip_repos"], kind: .list,
            defaultValue: .list([]),
            presentation: .listed("Command line only, by decision: defaults write "
                + "com.github.arubdesu.downtimer GitUpstreamSkipRepos -array <path>."),
            check: .none,
            title: "Repositories whose upstream is never asked"
        ),
        SettingEntry(
            key: "GitDirtyGraceDays", light: .git, group: "What fails the light",
            path: ["git", "dirty_grace_days"], kind: .integer(0...3_650),
            defaultValue: .number(7), presentation: .field, check: .range,
            title: "Days uncommitted changes may sit before they fail the light"
        ),
        SettingEntry(
            key: "GitRecipeRepoMaxAgeDays", light: .git, group: "What fails the light",
            path: ["git", "recipe_repo_max_age_days"], kind: .integer(0...3_650),
            defaultValue: .number(2), presentation: .field, check: .range,
            title: "Days an unfetched AutoPkg recipe repository may sit; 0 turns it off"
        ),
        SettingEntry(
            key: "GitToolchainRepos", light: .git, group: "Pin reports",
            path: ["git", "toolchain_repos"], kind: .list,
            defaultValue: .list([]), presentation: .elsewhere(repositories), check: .elsewhere,
            title: "Repositories whose pre-commit hooks and Terraform providers are checked "
                + "(the Tools column)"
        ),
        SettingEntry(
            key: "GitPinReportsEnabled", light: .git, group: "Pin reports",
            path: ["git", "pin_reports", "enabled"], kind: .toggle,
            defaultValue: .flag(true), presentation: .field, check: .none,
            title: "Read the pin audits' reports"
        ),
        SettingEntry(
            key: "GitTerraformReportPath", light: .git, group: "Pin reports",
            path: ["git", "pin_reports", "terraform_report"], kind: .text,
            defaultValue: .text("~/Library/AutoPkg/Cache/com.github.autopkg.arubdesu-recipes."
                + "terraformprovider.audit/terraform-lock-report.json"),
            presentation: .field, check: .none,
            title: "Where the Terraform pin audit leaves its report"
        ),
        SettingEntry(
            key: "GitPreCommitReportPath", light: .git, group: "Pin reports",
            path: ["git", "pin_reports", "precommit_report"], kind: .text,
            defaultValue: .text("~/Library/AutoPkg/Cache/com.github.autopkg.arubdesu-recipes."
                + "precommit.audit/pre-commit-pin-report.json"),
            presentation: .field, check: .none,
            title: "Where the pre-commit pin audit leaves its report"
        ),
        SettingEntry(
            key: "GitMaxReportAgeHours", light: .git, group: "Pin reports",
            path: ["git", "pin_reports", "max_report_age_hours"], kind: .decimal(1...8_760),
            defaultValue: .number(168), presentation: .field, check: .range,
            title: "Hours a pin report may age before it counts as stale"
        ),
        SettingEntry(
            key: "GitPreCommitCheckerPath", light: .git, group: "Pin reports",
            path: ["git", "precommit_checker_path"], kind: .text,
            defaultValue: .text(""), presentation: .field, check: .executableFile,
            title: "A script that checks the tools pre-commit configs run through entry:"
        ),
        SettingEntry(
            key: "GitHookToolVirtualenvs", light: .git, group: "Pin reports",
            path: ["git", "hook_tool_virtualenvs"], kind: .list,
            defaultValue: .list([]), presentation: .field, check: .none,
            title: "Virtualenvs a pre-commit hook's tool is looked for in, after the repo's .venv"
        ),
    ]

    /// The two AutoPkg keys this Mac sets and the cooldown's three get fields; the rest are
    /// listed by key.
    static let thirdParty: [SettingEntry] = [
        SettingEntry(
            key: "ManagedPackagesUnchecked", light: .thirdParty, group: "Whose apps these are",
            path: ["autopkg", "managed_packages_unchecked"], kind: .list,
            defaultValue: .list([]), presentation: .elsewhere(managedPackages),
            check: .elsewhere,
            title: "Team-managed packages not checked for a newer version (the Check column)"
        ),
        SettingEntry(
            key: "ManagedPackagesMine", light: .thirdParty, group: "Whose apps these are",
            path: ["autopkg", "managed_packages_mine"], kind: .list,
            defaultValue: .list([]), presentation: .elsewhere(managedPackages),
            check: .elsewhere,
            title: "Team-managed packages you manage yourself (the Mine column)"
        ),
        SettingEntry(
            key: "ManagedPackagesSnoozed", light: .thirdParty, group: "Whose apps these are",
            path: ["autopkg", "managed_packages_snoozed"], kind: .list,
            defaultValue: .list([]), presentation: .elsewhere(managedPackages),
            check: .elsewhere,
            title: "Newer versions snoozed until the next, as package@version (the Snooze button)"
        ),
        SettingEntry(
            key: "AutopkgInHouseTeamIDs", light: .thirdParty, group: "Whose apps these are",
            path: ["autopkg", "in_house_team_ids"], kind: .list,
            defaultValue: .list([]), presentation: .field, check: .teamIDs,
            title: "Signing teams whose apps are built here, so no upstream recipe exists"
        ),
        SettingEntry(
            key: "AutopkgMountDiskImagesForVersions", light: .thirdParty,
            group: "Reading versions",
            path: ["autopkg", "mount_disk_images_for_versions"], kind: .toggle,
            defaultValue: .flag(false), presentation: .field, check: .none,
            title: "Mount a cached disk image, read-only, to read a version a download does not "
                + "print"
        ),
        SettingEntry(
            key: "AutopkgCooldown", light: .thirdParty, group: "Cooldown",
            path: ["autopkg", "cooldown"], kind: .toggle,
            defaultValue: .flag(false), presentation: .field, check: .none,
            title: "Hold a new release for 16 to 72 hours before it blocks, at most one prompt "
                + "a day per app"
        ),
        SettingEntry(
            key: "AutopkgScannerReportPath", light: .thirdParty, group: "Cooldown",
            path: ["autopkg", "scanner_report_path"], kind: .text,
            defaultValue: .text(""), presentation: .field, check: .none,
            title: "Where your scanner processor leaves its report of verdicts by sha256"
        ),
        SettingEntry(
            key: "AutopkgScannerEndsCooldown", light: .thirdParty, group: "Cooldown",
            path: ["autopkg", "scanner_ends_cooldown"], kind: .toggle,
            defaultValue: .flag(false), presentation: .field, check: .none,
            title: "A clean scanner verdict ends a release's wait early"
        ),
        SettingEntry(
            key: "AutopkgPath", light: .thirdParty, group: "Reading versions",
            path: ["tool_paths", "autopkg"], kind: .text,
            defaultValue: .unset, presentation: .elsewhere(dependencies), check: .elsewhere,
            title: "autopkg"
        ),
        SettingEntry(
            key: "NvmNodejsOrgMirror", light: .thirdParty, group: "Reading versions",
            path: ["autopkg", "nvm_nodejs_org_mirror"], kind: .text,
            defaultValue: .text(""), presentation: .elsewhere(dependencies), check: .elsewhere,
            title: "nvm download mirror"
        ),
        SettingEntry(
            key: "NvmNodejsOrgMirrorCredential", light: .thirdParty, group: "Reading versions",
            path: ["autopkg", "nvm_nodejs_org_mirror_credential"], kind: .toggle,
            defaultValue: .flag(false), presentation: .elsewhere(dependencies), check: .elsewhere,
            title: "nvm mirror credential is in the login keychain"
        ),
    ] + autopkgListed

    /// AutoPkg's other keys, under *Advanced*, by key. Kind and default only draw the value.
    static let autopkgListed: [SettingEntry] = [
        listed("AutopkgAppDirs", ["autopkg", "app_dirs"], .list,
               .list(["/Applications", "~/Applications"])),
        listed("AutopkgAppScanMaxDepth", ["autopkg", "app_scan_max_depth"], .integer(0...99),
               .number(3)),
        listed("AutopkgCliTools", ["autopkg", "cli_tools"], .list,
               .list(["claude", "gh", "glab", "jq", "rg", "yq", "ffmpeg", "munkipkg"])),
        listed("AutopkgCliSearchPath", ["autopkg", "cli_search_path"], .list, .list([])),
        listed("AutopkgCliDiscovery", ["autopkg", "cli_discovery"], .toggle, .flag(true)),
        listed("AutopkgCliExecuteVersionFlag", ["autopkg", "cli_execute_version_flag"], .toggle,
               .flag(false)),
        listed("AutopkgCliCurrency", ["autopkg", "cli_currency_enabled"], .toggle, .flag(true)),
        listed("AutopkgToolboxCurrency", ["autopkg", "toolbox_currency_enabled"], .toggle,
               .flag(true)),
        listed("AutopkgReceiptCurrency", ["autopkg", "receipt_currency_enabled"], .toggle,
               .flag(true)),
        listed("AutopkgVersionMemo", ["autopkg", "version_memo"],
               .choice(["live", "shadow", "off"]), .text("live")),
        listed("AutopkgScopeCheck", ["autopkg", "scope_check"], .optionalToggle, .unset),
        listed("AutopkgOverrideDirs", ["autopkg", "override_dirs"], .list,
               .list(["~/Library/AutoPkg/RecipeOverrides"])),
        listed("AutopkgRecipeMapPath", ["autopkg", "recipe_map_path"], .text,
               .text("~/Library/Application Support/Downtimer/autopkg-recipe-map.json")),
        listed("AutopkgCacheDir", ["autopkg", "cache_dir"], .text,
               .text("~/Library/Application Support/Downtimer/autopkg-cache")),
        listed("SkipDownloadsOnLowData", ["autopkg", "skip_downloads_on_low_data"], .toggle,
               .flag(true)),
        listed("LowDataSkipThresholdMB", ["autopkg", "low_data_skip_threshold_mb"],
               .integer(0...100_000), .number(200)),
        listed("AutopkgHomebrewCaskHints", ["autopkg", "homebrew_cask_hints"], .toggle,
               .flag(true)),
        listed("AutopkgOperatorCacheThresholdGB", ["autopkg", "operator_cache_threshold_gb"],
               .integer(0...100_000), .number(2)),
        listed("BazelCacheThresholdGB", ["caches", "bazel_threshold_gb"],
               .integer(0...100_000), .number(10)),
        listed("GoCacheThresholdGB", ["caches", "go_threshold_gb"], .integer(0...100_000),
               .number(5)),
        listed("PipCacheThresholdGB", ["caches", "pip_threshold_gb"], .integer(0...100_000),
               .number(2)),
        listed("NpmCacheThresholdGB", ["caches", "npm_threshold_gb"], .integer(0...100_000),
               .number(2)),
        listed("PreCommitCacheThresholdGB", ["caches", "precommit_threshold_gb"],
               .integer(0...100_000), .number(1)),
        listed("AutopkgUnrecipeableAppsFail", ["autopkg", "unrecipeable_apps_fail"], .toggle,
               .flag(false)),
        listed("AutopkgMaxParallelChecks", ["autopkg", "max_parallel_checks"], .integer(1...64),
               .number(6)),
        listed("AutopkgStoreManagedBundleIDs", ["autopkg", "store_managed_bundle_ids"], .list,
               .list([])),
        listed("AutopkgUsageEnabled", ["autopkg", "usage", "enabled"], .toggle, .flag(true)),
        listed("AutopkgUsageDatabasePath", ["autopkg", "usage", "db_path"], .text,
               .text("/Library/Managed Installs/application_usage.sqlite")),
        listed("AutopkgUnusedAfterDays", ["autopkg", "usage", "unused_after_days"],
               .integer(1...36_500), .number(90)),
        listed("AutopkgApproachingDays", ["autopkg", "usage", "approaching_days"],
               .integer(0...36_500), .number(14)),
        listed("AutopkgUnmonitoredAppsUnused", ["autopkg", "usage", "unmonitored_apps_unused"],
               .toggle, .flag(false)),
        listed("AutopkgExemptMunkiManaged", ["autopkg", "usage", "exempt_munki_managed"],
               .toggle, .flag(true)),
        listed("AutopkgMunkiReportPath", ["autopkg", "usage", "munki_report_path"], .text,
               .text("/Library/Managed Installs/ManagedInstallReport.plist")),
        listed("AutopkgMunkiArchiveDir", ["autopkg", "usage", "munki_archive_dir"], .text,
               .text("/Library/Managed Installs/Archives")),
        listed("AutopkgMunkiArchiveMaxAgeDays", ["autopkg", "usage", "munki_archive_max_age_days"],
               .integer(0...36_500), .number(7)),
        listed("AutopkgMunkiCatalogDir", ["autopkg", "usage", "munki_catalog_dir"], .text,
               .text("/Library/Managed Installs/catalogs")),
        listed("AutopkgMunkiExemptLists", ["autopkg", "usage", "munki_exempt_lists"], .list,
               .list(["managed_installs_list", "managed_updates_list", "managed_uninstalls_list"])),
    ]

    private static func listed(
        _ key: String, _ path: [String], _ kind: SettingKind, _ defaultValue: SettingValue
    ) -> SettingEntry {
        SettingEntry(
            key: key, light: .thirdParty, group: "Advanced", path: path, kind: kind,
            defaultValue: defaultValue, presentation: .listed(listedByKey), check: .none,
            title: key
        )
    }

    static let everyLight: [SettingEntry] = [
        SettingEntry(
            key: "SplaySeconds", light: .everyLight, group: "When checks run",
            path: ["splay_seconds"], kind: .integer(0...3_600),
            defaultValue: .number(0), presentation: .field, check: .range,
            title: "Seconds a scheduled check may wait at random before it starts"
        ),
        SettingEntry(
            key: "DegradedChecks", light: .everyLight, group: "When checks run",
            path: ["degraded_checks"], kind: .optionalToggle,
            defaultValue: .unset, presentation: .field, check: .none,
            title: "A light whose tool is missing checks what it can (on) or fails (off)"
        ),
        SettingEntry(
            key: "EssentialsSettings", light: .everyLight, group: "When checks run",
            path: ["essentials_settings"], kind: .toggle,
            defaultValue: .flag(true), presentation: .elsewhere(setup), check: .elsewhere,
            title: "Essentials settings"
        ),
        SettingEntry(
            key: "RetryAttemptsPerSet", light: .everyLight, group: "Retrying a failed download",
            path: ["retry", "attempts_per_set"], kind: .integer(1...20),
            defaultValue: .number(3), presentation: .field, check: .range,
            title: "Attempts in each set"
        ),
        SettingEntry(
            key: "RetrySets", light: .everyLight, group: "Retrying a failed download",
            path: ["retry", "sets"], kind: .integer(1...20),
            defaultValue: .number(2), presentation: .field, check: .range,
            title: "Sets of attempts"
        ),
        SettingEntry(
            key: "RetryInitialBackoffSeconds", light: .everyLight,
            group: "Retrying a failed download",
            path: ["retry", "initial_backoff_seconds"], kind: .decimal(0...600),
            defaultValue: .number(2), presentation: .field, check: .range,
            title: "Seconds before the second attempt"
        ),
        SettingEntry(
            key: "RetryBackoffMultiplier", light: .everyLight, group: "Retrying a failed download",
            path: ["retry", "backoff_multiplier"], kind: .decimal(1...10),
            defaultValue: .number(2), presentation: .field, check: .range,
            title: "How much each wait grows"
        ),
        SettingEntry(
            key: "RetryPauseBetweenSetsSeconds", light: .everyLight,
            group: "Retrying a failed download",
            path: ["retry", "pause_between_sets_seconds"], kind: .decimal(0...3_600),
            defaultValue: .number(120), presentation: .field, check: .range,
            title: "Seconds between sets"
        ),
        SettingEntry(
            key: "FootprintMeasureChildren", light: .everyLight, group: "Footprint",
            path: ["footprint", "measure_children"], kind: .toggle,
            defaultValue: .flag(false), presentation: .field, check: .none,
            title: "Measure each child process a light starts"
        ),
        SettingEntry(
            key: "FootprintWatchdogCPUSeconds", light: .everyLight, group: "Footprint",
            path: ["footprint", "watchdog_cpu_seconds"], kind: .integer(0...86_400),
            defaultValue: .number(600), presentation: .field, check: .range,
            title: "CPU seconds a measured child may use before it is stopped; 0 turns it off"
        ),
        SettingEntry(
            key: "FootprintWatchdogMemoryMB", light: .everyLight, group: "Footprint",
            path: ["footprint", "watchdog_memory_mb"], kind: .integer(0...1_048_576),
            defaultValue: .number(4096), presentation: .field, check: .range,
            title: "MB a measured child may hold before it is stopped; 0 turns it off"
        ),
        SettingEntry(
            key: "FootprintWatchdogWallSeconds", light: .everyLight, group: "Footprint",
            path: ["footprint", "watchdog_wall_seconds"], kind: .integer(0...86_400),
            defaultValue: .number(1800), presentation: .field, check: .range,
            title: "Seconds any child may run before it is stopped; 0 turns it off"
        ),
        SettingEntry(
            key: "CoverageReportPath", light: .everyLight, group: "Where things are kept",
            path: ["coverage_report_path"], kind: .text,
            defaultValue: .text(""), presentation: .field, check: .none,
            title: "Where coverage-gaps.md is written; empty means beside the checkout"
        ),
        SettingEntry(
            key: "StatusPath", light: .everyLight, group: "Where things are kept",
            path: ["status_path"], kind: .text,
            defaultValue: .text("~/Library/Application Support/Downtimer/status.json"),
            presentation: .listed("No field: moving it moves the support folder the app and "
                + "the checks share, so it is set with defaults write and both restarted."),
            check: .none,
            title: "Where status.json, and so the support folder, is"
        ),
        SettingEntry(
            key: "PythonPath", light: .everyLight, group: "Where things are kept",
            path: ["tool_paths", "managed_python3"], kind: .text,
            defaultValue: .unset, presentation: .elsewhere(dependencies), check: .elsewhere,
            title: "managed_python3"
        ),
        SettingEntry(
            key: "ProvenanceHelperPath", light: .everyLight, group: "Where things are kept",
            path: ["tool_paths", "provenance_helper"], kind: .text,
            defaultValue: .unset,
            presentation: .listed("No field: dependencies.json does not list the helper, so "
                + "no preflight verifies a path for it."),
            check: .none,
            title: "The signing helper beside the daemon"
        ),
    ]

    /// The app's own settings, which the daemon never reads, and `IconOrientation`, which both do.
    static let app: [SettingEntry] = [
        SettingEntry(
            key: "IndicatorPalette", light: .app, group: "How it looks",
            path: ["indicator_palette"], kind: .choice(["accessible", "traffic"]),
            defaultValue: .text("accessible"), presentation: .field, check: .choice,
            title: "Square colors: accessible (orange) or traffic (green and red)"
        ),
        SettingEntry(
            key: "SidebarEmoji", light: .app, group: "How it looks",
            path: nil, kind: .toggle,
            defaultValue: .flag(true), presentation: .field, check: .none,
            title: "Emoji on the Resolutions window's categories"
        ),
        SettingEntry(
            key: "IconOrientation", light: .app, group: "How it looks",
            path: ["icon_orientation"], kind: .choice(["horizontal", "vertical"]),
            defaultValue: .text("horizontal"), presentation: .field, check: .choice,
            title: "The menubar squares in a row or a column"
        ),
        SettingEntry(
            key: "IconSize", light: .app, group: "How it looks",
            path: nil, kind: .choice(["regular", "larger"]),
            defaultValue: .text("regular"), presentation: .field, check: .choice,
            title: "The menubar squares' size: regular (5pt) or larger (7pt in a row, 6pt and "
                + "touching in a column)"
        ),
        SettingEntry(
            key: "FootprintMenuEnabled", light: .app, group: "How it looks",
            path: nil, kind: .toggle,
            defaultValue: .flag(false), presentation: .elsewhere(setup), check: .elsewhere,
            title: "Footprint menu in the status menu"
        ),
        SettingEntry(
            key: "TerminalBundleIdentifier", light: .app, group: "Open in Terminal",
            path: nil, kind: .text,
            defaultValue: .text(""), presentation: .field, check: .installedApplication,
            title: "The terminal Open in Terminal uses, by bundle identifier; empty uses the "
                + "Mac's default terminal"
        ),
    ]
}
