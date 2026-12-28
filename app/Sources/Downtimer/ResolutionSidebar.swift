import AppKit
import UniformTypeIdentifiers

/// The slim column of category buttons down the side of the Resolution window.
///
/// The outline answers "what is wrong, in order of effort". It cannot answer "is my App Store
/// stuff fine", because that means expanding headers until you find out — and the answer is often
/// that there is nothing there, which is a reassuring fact the tree can only express by omission.
/// The sidebar states it directly: one row per category, its verdict on the face of it, and a
/// click that jumps to the detail instead of a hunt through drop-downs.
enum SidebarCategory: String, CaseIterable {
    // Grouped and ordered by the light that owns them, matching LIGHT_ORDER and the menu. The
    // sidebar reinforces one ordering rather than inventing a second.
    case dependencies
    case appleUpdates = "apple-updates"
    case appleBundled = "apple-bundled"
    case macAppStore = "mac-app-store"
    case gitRepos = "git-repos"
    case duplicateRepos = "duplicate-recipe-repos"
    case referenceClones = "reference-clones"
    case terraform
    case precommit = "pre-commit"
    case autopkgRepos = "autopkg-repos"
    case autopkgOverrides = "autopkg-overrides"
    case autopkgRecipes = "autopkg-recipes"
    case autopkgUpdates = "autopkg-updates"
    case recipeFeeds = "recipe-feeds"
    case autopkgChecks = "autopkg-checks"
    case jetbrainsToolbox = "jetbrains-toolbox"
    case munkiManaged = "munki-managed"
    case carafe
    case workbrew
    case brewfile
    case inHouse = "in-house"
    case cliTools = "cli-tools"
    case cliToolRepos = "cli-tool-repos"
    case pkgReceipts = "pkg-receipts"
    case selfUpdating = "self-updating"
    case stagedUpdates = "staged-updates"
    case rosetta
    case autopkgCache = "autopkg-cache"
    case bazelCache = "bazel-cache"
    case goCache = "go-cache"
    case pipCache = "pip-cache"
    case npmCache = "npm-cache"
    case unusedApps = "unused-apps"
    case appLeftovers = "app-leftovers"

    /// Which light owns this, so the column groups the way the menu does. Mirrors
    /// `LIGHT_BY_CATEGORY` in resolutions.py; the daemon is the source of truth for findings, but
    /// a verified-only category has no finding to include the answer.
    /// Which light owns this, or `Self.prerequisite` for the row no light owns.
    var light: String {
        switch self {
        case .dependencies:
            // Not a light's. The tools here are required by different lights - osqueryi by
            // apple, git by git, autopkg by third-party, the interpreter by all of them - so
            // filing the row under any one of them picks a winner arbitrarily. It sits above
            // the lights instead, which is also where it belongs in reading order: nothing
            // below it can be trusted if something here is unusable.
            return Self.prerequisite
        case .appleUpdates, .appleBundled, .macAppStore:
            return "apple"
        case .gitRepos, .duplicateRepos, .referenceClones, .terraform, .precommit:
            return "git"
        case .autopkgRepos, .autopkgOverrides, .autopkgRecipes, .autopkgUpdates, .recipeFeeds,
             .autopkgChecks, .jetbrainsToolbox, .munkiManaged, .carafe, .workbrew, .brewfile,
             .inHouse, .cliTools, .cliToolRepos, .pkgReceipts, .selfUpdating, .stagedUpdates,
             .rosetta, .autopkgCache, .bazelCache, .goCache, .pipCache, .npmCache, .unusedApps,
             .appLeftovers:
            return "thirdparty"
        }
    }

    /// Whether any row of this category can block its light in some configuration. False is
    /// `categories.QUIET_CATEGORIES`, which the daemon derives from each category's `blocks` and
    /// the ones it declares block per row; `test_classification` compares the two in both
    /// directions, so a category the daemon lets block is never folded away here. *Duplicates*
    /// and *App recipes* are not quiet although their default is optional: a duplicate with
    /// unpushed work blocks, and so does an app with no `.install` under
    /// `AutopkgUnrecipeableAppsFail`.
    var canBlockALight: Bool {
        switch self {
        // Terraform and pre-commit never block: decision *Pre-commit and Terraform findings
        // never fail a light, and a repo is checked only when ticked*.
        case .appleBundled, .referenceClones, .terraform, .precommit, .munkiManaged, .inHouse,
             .cliToolRepos, .autopkgCache, .bazelCache, .goCache, .pipCache, .npmCache:
            return false
        case .dependencies, .appleUpdates, .macAppStore, .gitRepos, .duplicateRepos,
             .autopkgRepos, .autopkgOverrides, .autopkgRecipes, .autopkgUpdates,
             .recipeFeeds, .autopkgChecks, .jetbrainsToolbox, .cliTools, .pkgReceipts,
             .selfUpdating, .stagedUpdates, .rosetta, .unusedApps, .carafe, .workbrew, .brewfile,
             .appLeftovers:
            return true
        }
    }

    /// Whether the column draws this category only while it has a finding or a confirmation.
    /// Every other category keeps its place whatever it says, so the column does not move under
    /// the reader; these are one per package manager, and on a Mac without that manager a row
    /// saying so would be a category about software that is not there.
    var appearsOnlyWithRows: Bool {
        switch self {
        case .carafe, .workbrew, .brewfile: return true
        // One per build tool, for the same reason: on a Mac without Bazel, a Bazel row is noise.
        case .bazelCache, .goCache, .pipCache, .npmCache: return true
        default: return false
        }
    }

    /// What this category covers, in the terms somebody would ask about it.
    ///
    /// Written here rather than in the daemon because it has to be available when there is *no*
    /// finding — which is exactly when somebody clicks a row to ask what it even means. A
    /// finding has its own `detail`; an empty category would otherwise have nothing, and
    /// clicking it did nothing at all.
    var explanation: String {
        switch self {
        case .dependencies:
            return """
                The tools downtimer itself needs — the managed interpreter, osqueryi and the \
                macadmins extension, autopkg, and git — each with a minimum version and a \
                signing authority it has to satisfy. Not the tools on your machine; that is \
                CLI tools, further up.
                """
        case .appleUpdates:
            return """
                What `softwareupdate --list` offers this Mac: macOS updates, Safari, and the \
                other system software Apple delivers through Software Update. They install from \
                Software Update in System Settings, and a macOS update restarts the Mac. Only a \
                new scan can say one is no longer offered, so re-scan Apple afterwards; \
                Re-check This cannot answer for these.
                """
        case .appleBundled:
            return """
                Apps signed with Apple's system-software identity, which means the OS updates \
                them and autopkg has no business trying. Safari and the beta Feedback Assistant \
                land here.
                """
        case .macAppStore:
            return """
                Apps the store delivered, identified by a receipt in the bundle, a store signing \
                authority, or a Spotlight adam ID. The store is their update channel; light 1 \
                separately compares versions for the ones Apple will name a version for.
                """
        case .gitRepos:
            return """
                Every repo under the configured roots, checked for four things: on its default \
                branch, level with its upstream, no uncommitted changes, and not detached. \
                Recent uncommitted work is forgiven — somebody mid-task is not a finding.
                """
        case .duplicateRepos:
            return """
                The same repo checked out in more than one place. Reported because one copy \
                usually has work that exists nowhere else, which a tidy-up would destroy.
                """
        case .referenceClones:
            return """
                Full clones of projects you read rather than commit to, with history and \
                vendored submodules the reading does not need. Never a fault and never \
                automated: the checkout works, the question is whether the disk is worth it. \
                Decided from two local facts — no commit of yours for a year, and a remote you \
                have not declared as yours — because push access cannot be established offline.
                """
        case .terraform:
            return """
                Terraform provider locks compared against the registry, from the pin reports \
                the AutoPkg auditors write. Only for repositories ticked in the Tools column of \
                Settings → Repositories, and never fails the light.
                """
        case .precommit:
            return """
                Pre-commit hook revisions compared against their upstream tags, from the same \
                pin reports, and the tools the hooks run. Only for repositories ticked in the \
                Tools column of Settings → Repositories, and never fails the light.
                """
        case .autopkgRepos:
            return """
                Recipe repos autopkg is configured to search. Reported when a configured path \
                is not on disk, which makes every recipe lookup walk somewhere that cannot match.
                """
        case .autopkgOverrides:
            return """
                Apps with a reachable `.install` recipe but no override yet. An override is what \
                makes a recipe checkable, so these are the apps one command away from being \
                audited at all. Also overrides autopkg refuses to run because a parent recipe, \
                processor or script changed since they were trusted.
                """
        case .autopkgRecipes:
            return """
                Apps measured against the public autopkg index: whether a recipe exists, whether \
                it has an `.install` variant, and whether the check found anything newer upstream.
                """
        case .autopkgUpdates:
            return """
                Overrides that ran, found a newer version upstream and downloaded it. The \
                install is all that is left, which makes these the cheapest work in the light \
                — one `autopkg run` per app, no download and no decision.
                """
        case .recipeFeeds:
            return """
                Apps with an override that also have an update feed of their own, a Sparkle \
                feed the bundle declares or a known update service, compared against that feed \
                beside the recipe check. An app behind its own feed while the check says current \
                fails the light: the recipe reads a feed that has stopped moving. Pointing the \
                override's SPARKLE_FEED_URL at the app's Sparkle feed, or the app's own updater, \
                closes it. A feed that cannot be read changes nothing.
                """
        case .autopkgChecks:
            return """
                Overrides whose check reached no verdict this run. A check that failed fails \
                the light until the recipe, its override or its repo is fixed, and its row \
                runs the same check verbosely. A check GitHub's rate limit refused keeps the \
                answer its last check measured and fails nothing: the limit lifts within the \
                hour, sooner with a token AutoPkg can send.
                """
        case .jetbrainsToolbox:
            return """
                IDEs JetBrains Toolbox installed, found at the paths its own state.json records \
                and kept out of the recipe pipeline. Each bundle's version is compared with the \
                newest release JetBrains publishes for the channel Toolbox follows; one that \
                could not be compared is reported, never counted as current.
                """
        case .munkiManaged:
            return """
                Apps and items munki's resolved manifest lists on this Mac. Your IT team patches \
                them: an item with a newer version waiting in munki's report is listed, and \
                Managed Software Center installs it, so it never fails a light. Settings → \
                Managed Packages unticks Check for one, snoozes a version, or ticks Mine to \
                manage it yourself.
                """
        case .carafe:
            return """
                Homebrew formulae munki installs through carafe, read from the scripts of the \
                items munki enforces. munki puts each back; a newer version is reported and \
                fails nothing, unless Mine is ticked for it in Settings → Managed Packages.
                """
        case .workbrew:
            return """
                Formulae and casks in a Homebrew prefix Workbrew owns. Workbrew puts each back; \
                a newer version is reported and fails nothing, unless Mine is ticked for it in \
                Settings → Managed Packages.
                """
        case .brewfile:
            return """
                Formulae and casks your Brewfile declares. They are yours, so one behind fails \
                the light with brew upgrade to close it, and the next brew bundle puts back \
                any you remove without removing its line.
                """
        case .inHouse:
            return """
                Apps signed by a team listed as in-house, or with no Developer ID at all. \
                Either way there is no published release to compare a version against. It does \
                not mean somebody here built them.
                """
        case .cliTools:
            return """
                Tracked command-line binaries on your shell's search path, with the version read \
                from each and compared against what its `.download` recipe resolves.
                """
        case .cliToolRepos:
            return """
                Tracked tools whose recipe lives in a repo autopkg has not been given, so no \
                upstream version can be resolved for them at all.
                """
        case .selfUpdating:
            return """
                Apps no autopkg `.install` covers that have an updater of their own, compared \
                against that updater's feed: a Sparkle appcast the app declares, or an update \
                service on a short checked list. Behind its feed fails the light, because \
                opening the app hands the update to the vendor's own updater. A feed that \
                cannot be read, or none declared, is listed and never fails it.
                """
        case .stagedUpdates:
            return """
                Updates an app's Squirrel updater has downloaded and staged, which its ShipIt \
                helper moves over the installed app when the app quits. One older than the \
                installed copy fails the light, because quitting would put the older release \
                back; removing the staged update closes it. One newer or the same applies on \
                quit, and one whose version did not read is listed and never fails it.
                """
        case .rosetta:
            return """
                Apps and command-line tools that would run under Rosetta on this Mac: an \
                executable with no arm64 slice, or a universal app set to Open using Rosetta in \
                Get Info. One whose recipe can fetch an arm64 build instead fails the light, and \
                so does the Rosetta setting; one with no arm64 build known is listed and never \
                fails it. A universal install whose recipe offers an arm64-only build is listed \
                as optional, with the disk it would save.
                """
        case .autopkgCache:
            return """
                AutoPkg's own cache, measured against a size threshold (2 GB unless \
                AutopkgOperatorCacheThresholdGB says otherwise). Over it, each recipe's cache is \
                a line of its own, largest first, cleared by autopkg's clear-cache; the app is \
                never touched. A cleared recipe downloads again on its next run. A large cache is \
                not a fault, so this never fails a light.
                """
        case .bazelCache:
            return """
                Bazel's output bases, one per checkout it built. One whose checkout is gone is \
                listed at any size, removed directly since Bazel cannot clean it any more; one \
                whose checkout is still here is listed with bazel clean --expunge_async while \
                the total is over its threshold (10 GB unless BazelCacheThresholdGB says \
                otherwise). A large cache is not a fault, so this never fails a light.
                """
        case .goCache:
            return """
                Go's build cache, measured against a size threshold (5 GB unless \
                GoCacheThresholdGB says otherwise). Over it, go clean -cache clears it; the next \
                build rebuilds what it needs. This never fails a light.
                """
        case .pipCache:
            return """
                pip's download and wheel cache, measured against a size threshold (2 GB unless \
                PipCacheThresholdGB says otherwise). Over it, pip cache purge clears it; the \
                next install downloads again. This never fails a light.
                """
        case .npmCache:
            return """
                npm's package cache, measured against a size threshold (2 GB unless \
                NpmCacheThresholdGB says otherwise). Over it, npm cache clean --force clears it; \
                the next install downloads again. This never fails a light.
                """
        case .pkgReceipts:
            return """
                Installer packages the receipt database records that no app or command-line \
                row already covers — MacAdmins Python, Outset and the like — each compared \
                against what its recipe resolves. Packages munki enforces are your IT team's \
                and are listed, never compared. Only a package matched by a recipe that names \
                it, with an `.install` autopkg can reach, fails the light.
                """
        case .unusedApps:
            return """
                Apps nobody has opened for longer than the idle threshold, dated from munki's \
                usage database and Spotlight's last-used metadata, whichever saw the app more \
                recently. They are unpatched code whose liability an uninstall ends rather than \
                a patch. One worth keeping is kept by opening it: Open App on its row, then \
                Re-check This.
                """
        case .appLeftovers:
            return """
                What removed apps left behind: folders in Containers, Group Containers, \
                Application Support and Caches, and preference files, named exactly for a \
                bundle id no installed app has, listed only where a container or a Homebrew cask \
                names the owner. These cost disk and never fail a light. A launchd job whose \
                program is gone, or a privileged helper whose app is gone, does fail it, because \
                removing the job is the known fix.
                """
        }
    }

    /// The pseudo-light for categories that precede all three rather than belonging to one.
    static let prerequisite = "prerequisite"

    /// The system icon that says what this is about faster than the label does.
    ///
    /// Read from disk through `NSWorkspace` rather than shipped as assets: these are the icons
    /// the user already associates with the thing, they follow the OS through a redesign, and
    /// nothing here has to be redrawn when Apple changes them.
    var iconPath: String? {
        switch self {
        case .appleUpdates:
            // Software Update's own icon, included in the app bundle CoreServices keeps for it.
            return "/System/Library/CoreServices/Software Update.app"
        case .appleBundled:
            // The Mac itself. `SystemSettings` is where OS updates live, and its icon is the one
            // somebody recognizes for "the operating system".
            return "/System/Applications/System Settings.app"
        case .dependencies:
            // An inventory of what has to be present and at what version, which is the same
            // question System Information answers about the machine.
            return "/System/Applications/Utilities/System Information.app"
        case .macAppStore:
            return "/System/Applications/App Store.app"
        case .gitRepos, .duplicateRepos, .referenceClones, .autopkgRepos:
            return nil  // a folder, supplied by folderIcon below
        case .autopkgUpdates, .recipeFeeds, .autopkgChecks:
            return "/System/Applications/Utilities/Terminal.app"
        case .jetbrainsToolbox:
            return "/Applications/JetBrains Toolbox.app"
        case .munkiManaged:
            return "/Applications/Managed Software Center.app"
        case .cliTools:
            // Literally about command-line tools, so Terminal is the apter home for this icon
            // than the requirements row, which is about what downtimer runs rather than what is
            // installed to be run.
            return "/System/Applications/Utilities/Terminal.app"
        case .selfUpdating:
            // The system's own updater, for the apps that bring theirs.
            return "/System/Library/CoreServices/Software Update.app"
        case .pkgReceipts:
            // The app that records a receipt for every package it installs.
            return "/System/Library/CoreServices/Installer.app"
        case .unusedApps:
            return "/System/Applications/Utilities/Disk Utility.app"
        default:
            return nil
        }
    }

    /// True where the row is about directories, so the window uses the Finder folder icon.
    var usesFolderIcon: Bool {
        switch self {
        case .gitRepos, .duplicateRepos, .referenceClones, .autopkgRepos, .cliToolRepos:
            return true
        default:
            return false
        }
    }

    /// Short enough for a slim column, and named the way somebody would say it out loud.
    var label: String {
        switch self {
        case .dependencies: return "Dependencies"
        case .appleUpdates: return "Software Update"
        case .appleBundled: return "macOS"
        case .macAppStore: return "App Store"
        case .gitRepos: return "Git repos"
        case .duplicateRepos: return "Duplicates"
        case .referenceClones: return "Large clones"
        case .terraform: return "Terraform"
        case .precommit: return "Pre-commit"
        case .autopkgRepos: return "Recipe repos"
        case .autopkgOverrides: return "Overrides"
        case .autopkgRecipes: return "App recipes"
        case .autopkgUpdates: return "Updates ready"
        case .recipeFeeds: return "Recipe feeds"
        case .autopkgChecks: return "Recipe checks"
        case .jetbrainsToolbox: return "JetBrains"
        case .munkiManaged: return "IT-managed"
        case .carafe: return "carafe"
        case .workbrew: return "Workbrew"
        case .brewfile: return "Brewfile"
        case .inHouse: return "In-house"
        case .cliTools: return "CLI tools"
        case .cliToolRepos: return "CLI recipes"
        case .pkgReceipts: return "Packages"
        case .selfUpdating: return "Self-updating"
        case .stagedUpdates: return "Staged updates"
        case .rosetta: return "Rosetta"
        case .autopkgCache: return "AutoPkg cache"
        case .bazelCache: return "Bazel cache"
        case .goCache: return "Go cache"
        case .pipCache: return "pip cache"
        case .npmCache: return "npm cache"
        case .unusedApps: return "Unused apps"
        case .appLeftovers: return "Leftovers"
        }
    }
}

/// What a category's button should say, once findings and confirmations are both counted.
enum SidebarVerdict {
    /// Something here fails a light.
    case blocking(Int)
    /// Findings, but none a light fails over.
    case optional(Int)
    /// Findings with nothing anybody can do now (`actionable` false: an App Store update inside
    /// its grace window, a rate-limited recipe check). Neither work nor nothing: listed, counted
    /// as work nowhere, and never read as examined-and-clean.
    case waiting(Int)
    /// Findings the operator snoozed, with nothing else outstanding but release waits: the
    /// *Snoozed* group under the lights says when each snooze ends. Not *waiting*, which is kept
    /// for a release that is cooling off: a snooze is the operator's decision, not a measurement.
    case snoozed(Int)
    /// Nothing outstanding, and something was actually checked.
    case confirmed(Int)
    /// Examined, with nothing to report. The reassuring answer, and distinct from the one below.
    case clean
    /// Not examined, so there is nothing to claim either way: the daemon's `checked` list leaves
    /// the category out because the artifact behind it was never written or could not be read -
    /// its check could not run, or setup has not reached the tool it needs.
    case notChecked
    /// Not examined because a setting switched its check off (`checks_off`), carrying that
    /// setting's preference key: `GitToolchainRepos` for Terraform and pre-commit,
    /// `ScanSoftwareUpdate` for Software Update. The person's choice, unlike `notChecked`.
    case switchedOff(String)

    /// The friendly face. Paired with a word in `summary`, never on its own: an emoji conveys no
    /// meaning to a screen reader, and font vendors disagree about what each one looks like.
    var emoji: String {
        switch self {
        case .blocking: return "🙅"
        case .optional: return "🤷"
        case .waiting: return "🧘"
        case .snoozed: return "💤"
        case .confirmed: return "🙌"
        case .clean: return "👍"
        case .notChecked: return "😴"
        case .switchedOff: return "🔕"
        }
    }

    /// The same verdict in words, which is what actually conveys it.
    var summary: String {
        switch self {
        case .blocking(let count): return "\(count) to fix"
        case .optional(let count): return "\(count) optional"
        case .waiting(let count): return "\(count) waiting"
        case .snoozed(let count): return "\(count) snoozed"
        case .confirmed(let count): return "\(count) fine"
        case .clean: return "nothing to do"
        case .notChecked: return "not checked"
        case .switchedOff: return "switched off"
        }
    }

    /// The outline's shape, which shows the verdict without its color: solid for work a light
    /// fails over, dashed for work that is worth doing and fails nothing, none for the rest. A
    /// dash is the one difference that survives *Differentiate without color*, the monochrome
    /// palette and a display that flattens the tint, the same reason the menubar's squares
    /// differ by fill and not by hue alone.
    var outline: SidebarOutline {
        switch self {
        case .blocking: return .solid
        case .optional: return .dashed
        case .waiting, .snoozed, .confirmed, .clean, .notChecked, .switchedOff: return .none
        }
    }

    /// The category's fill in the given palette. Drawn by `SidebarPillBackground`, not by a
    /// button bezel.
    ///
    /// `NSButton.bezelColor` was tried first and does nothing here: an `.inline` bezel draws its
    /// own translucent fill and ignores the property, so every row stayed the same gray however
    /// saturated the color passed in. Drawing the category directly is the only way to control it.
    /// The work rows share the failing hue of the menubar's palette, at two strengths, so the
    /// column and the icon agree about what color "something to do" is.
    func fill(palette: IndicatorPalette = .accessible) -> NSColor {
        switch self {
        case .blocking: return Self.workHue(palette).withAlphaComponent(0.28)
        case .optional: return Self.workHue(palette).withAlphaComponent(0.12)
        case .notChecked, .switchedOff:
            return NSColor.quaternaryLabelColor.withAlphaComponent(0.25)
        case .waiting, .snoozed, .confirmed, .clean: return NSColor.quaternaryLabelColor
        }
    }

    /// The outline's color, or nil for the rows that should stay quiet. An outline is what makes
    /// a tinted fill read as deliberate rather than as a rendering artifact, and it survives a
    /// display or a color deficiency that flattens the fill itself.
    func stroke(palette: IndicatorPalette = .accessible) -> NSColor? {
        switch outline {
        case .solid: return Self.workHue(palette)
        case .dashed: return Self.workHue(palette).withAlphaComponent(0.8)
        case .none: return nil
        }
    }

    /// The menubar's failing color for this palette: orange, red, or the label color when no hue
    /// may convey meaning. Dynamic system colors, so both appearances keep their contrast.
    static func workHue(_ palette: IndicatorPalette) -> NSColor {
        StatusIndicatorImage.color(for: .fail, palette: palette)
    }

    /// Whether the label is drawn bold. Weight gives the same emphasis as the wash for anyone
    /// who cannot separate it from the surrounding gray, which is the point of having both.
    var isEmphasized: Bool {
        if case .blocking = self { return true }
        return false
    }

    /// Why nothing needs doing, for the rows with nothing to jump to.
    ///
    /// Each verdict means something different by "empty", and that difference is the whole
    /// reason the column distinguishes six of them rather than two.
    var reasonNoActionIsNeeded: String {
        switch self {
        case .blocking(let count):
            return localized("""
                \(count) things here fail this light, and the first is selected below.
                """)
        case .optional(let count):
            return localized("""
                \(count) things here are worth doing and none of them fail a light, so they \
                wait for a spare twenty minutes rather than for attention.
                """)
        case .waiting(let count):
            return localized("""
                \(count) things here are listed with nothing anybody can do about them yet, so \
                they are not work. They are not nothing either: each says below what it waits on.
                """)
        case .snoozed(let count):
            return localized("""
                \(count) things here are snoozed, so they fail nothing and are counted as work \
                nowhere until each snooze ends. The Snoozed group below the lights says when.
                """)
        case .confirmed(let count):
            return localized("""
                \(count) things were checked and are fine. Nothing to do, and the evidence is \
                listed below rather than merely asserted.
                """)
        case .clean:
            return """
                Examined on the last pass with nothing to report. Not the same as unexamined — \
                that says so instead.
                """
        case .notChecked:
            return """
                Not examined on the last pass, so there is nothing to claim either way: the \
                check could not run, or setup has not reached the tool it needs, which the \
                setup bar in the status menu names. It stays in view under Hide Complete \
                until it is checked.
                """
        case .switchedOff(let setting) where setting == ToolchainRepoList.preferenceKey:
            // A list, not a switch: nothing is "on again", a repository is ticked.
            return """
                Not examined, because no repository is ticked in the Tools column of Settings → \
                Repositories (\(setting)). Nothing is claimed either way until one is.
                """
        case .switchedOff(let setting):
            return """
                Not examined, because the \(setting) setting switches this check off. Nothing \
                is claimed either way until it is on again.
                """
        }
    }

    /// Emphasis only. A button reading "3 to fix" says so with or without this.
    var tint: NSColor {
        switch self {
        case .blocking: return .systemOrange
        case .optional, .waiting, .snoozed: return .secondaryLabelColor
        case .confirmed, .clean: return .systemTeal
        case .notChecked, .switchedOff: return .tertiaryLabelColor
        }
    }
}

/// One light's group of categories, under its section label.
struct SidebarSection: Identifiable {
    let light: String
    let label: String
    let rows: [SidebarPill]
    /// The quiet categories drawn behind this section's own fold line, at the bottom of the
    /// section. Filled only by `SidebarModel.visibleSections`; in `SidebarModel.sections` every
    /// category is in `rows` and this is empty, so a verdict never depends on what is folded.
    var folded: [SidebarPill] = []
    /// The light's switch is off (T48): drawn as its section label and switch alone, with no
    /// category and no fold line, so the switch stays where it can be turned back on.
    var isHidden = false
    var id: String { light }
    /// Whether the label carries a switch: each light's does, *Requirements* does not, because
    /// hiding what downtimer needs is how it gets forgotten.
    var hasSwitch: Bool { light != SidebarCategory.prerequisite }
}

/// One active snooze as the *Snoozed* group lists it: what it covers and when it ends.
struct SnoozedEntry: Equatable {
    let record: SnoozeRecord
    /// Nil for a snooze that lasts until the evidence changes.
    let until: Date?

    /// The category's label, then the item's name for an item snooze: "Rosetta: beta".
    var subject: String {
        let category = SidebarCategory(rawValue: record.category)?.label ?? record.category
        let name = record.item.split(separator: "\t", maxSplits: 1).first.map(String.init) ?? ""
        return name.isEmpty ? category : "\(category): \(name)"
    }
}

/// The *Snoozed* group under the lights (T47): one category button for everything snoozed,
/// built by the app from the report's `snoozes`, present only while something is snoozed.
/// Not a `SidebarCategory`: a snooze is the operator's decision, not a measurement, so the
/// daemon declares no category for it and `test_classification` has nothing to compare.
struct SnoozedGroup: Equatable {
    /// Nearest end first; the snoozes that wait on the evidence after every dated one.
    let entries: [SnoozedEntry]

    static let label = "Snoozed"

    /// The active snoozes in `snoozes`, without those of a light switched off. Nil when none,
    /// so the group and its section label are not drawn at all.
    static func from(_ snoozes: [SnoozeRecord], lightsOff: Set<String> = []) -> SnoozedGroup? {
        let entries = snoozes
            .filter { $0.state == "active" && !lightsOff.contains($0.light) }
            .map { SnoozedEntry(record: $0, until: SnoozeWording.date($0.untilUTC)) }
            // Dated ends in order, then the evidence snoozes in the order the daemon listed them.
            .enumerated().sorted { lhs, rhs in
                let (left, right) = (lhs.element.until, rhs.element.until)
                if let left, let right, left != right { return left < right }
                if (left == nil) != (right == nil) { return left != nil }
                return lhs.offset < rhs.offset
            }
            .map(\.element)
        return entries.isEmpty ? nil : SnoozedGroup(entries: entries)
    }

    /// The verdict line: the count and the nearest end, "2 snoozed · Sat, Nov 21, 9:00 AM".
    func summary(now: Date = Date()) -> String {
        let count = SidebarVerdict.snoozed(entries.count).summary
        guard let nearest = entries.first?.until else {
            // Short enough for the column with three-digit counts; the tooltip says it in full.
            return count + " · " + "until a change"
        }
        return count + " · " + SnoozeWording.end(nearest, now: now)
    }

    /// The tooltip: every snooze's exact end in local time, one per line.
    var exactEnds: String {
        entries.map { entry in
            let end = entry.until.map { SnoozeWording.exactEnd($0) }
            return entry.subject + ": " + (end ?? "until the evidence changes")
        }.joined(separator: "\n")
    }
}

/// One category's sidebar button: what it says, how it is outlined, and what it reads to VoiceOver.
struct SidebarPill: Identifiable {
    let category: SidebarCategory
    let verdict: SidebarVerdict
    /// The section label it sits under, so a screen reader hears the group as well as the row.
    let section: String
    /// Tools here a check could not compare (`NotCompared.count`), 0 for none. Beside the
    /// verdict, never part of it: it moves no outline, fill or *Hide Complete* decision.
    var notCompared = 0
    var id: String { category.rawValue }

    /// The verdict line: the verdict's own words, then "· 77 not compared" when any were not.
    var summary: String {
        guard notCompared > 0 else { return verdict.summary }
        return verdict.summary + " · " + localized("\(notCompared) not compared")
    }
    var accessibilityLabel: String { "\(section), \(category.label), \(summary)" }
    var toolTip: String { "\(category.label): \(summary)" }
    /// Drawn in the tertiary label color, because there is nothing to claim either way.
    var isUnexamined: Bool {
        switch verdict {
        case .notChecked, .switchedOff: return true
        default: return false
        }
    }
}

/// The category column of the Resolution window, kept out of `SidebarView` so it can be
/// asserted. `ResolutionWindow` hands it the report on every rebuild and receives each click
/// through `choose`, which describes the category and reveals its target in the AppKit outline.
@MainActor
final class SidebarModel: ObservableObject {
    @Published private(set) var sections: [SidebarSection] = []
    /// The menubar's palette, with *Differentiate without color* already applied by the caller,
    /// so the column's work rows are the color of a failing square - and colorless when asked.
    @Published private(set) var palette: IndicatorPalette = .accessible
    @Published private(set) var showsEmoji = AppConfig.defaultSidebarEmoji
    /// The title bar's *Hide*: categories `hiddenWhenQuiet` leave the column. `sections` keeps every
    /// category either way, so a verdict never depends on what is drawn.
    @Published var hidesQuiet = AppConfig.defaultHidesQuiet
    /// *Hide Optional*: dashed categories, whose work no light waits on, leave the column too.
    @Published var hidesOptional = AppConfig.defaultHidesOptional
    /// Whether each light's fold arrived open this sitting. Decided once per sitting by
    /// `foldArrivesOpen`, at the first report after `awaitArrival`, for every light's fold at
    /// once; after that only `foldChoices` moves a fold, so a reload never opens or closes one
    /// under the reader.
    @Published private(set) var foldsArrivedOpen = false
    /// A fold the person clicked, or a landing opened, by light: it holds until the window
    /// closes. Per light, so opening *Third-party*'s fold leaves *Apple*'s where it was.
    @Published private(set) var foldChoices: [String: Bool] = [:]
    /// The lights whose switch is off (T48), mirrored from `ResolutionDisplay.hiddenLights`,
    /// which persists them. Their sections are drawn as a label and a switch alone; `sections`
    /// keeps every category, so no verdict and no fold's arrival depends on a switch.
    @Published var hiddenLights: Set<String> = []
    /// Whether a profile forces the switches, so they are drawn and cannot be moved.
    @Published var switchesAreManaged = false
    /// The *Snoozed* group (T47), nil while nothing is snoozed.
    @Published private(set) var snoozed: SnoozedGroup?
    /// A switch's click: the light and whether it is now shown. The window persists it and hands
    /// the new set back through `hiddenLights`.
    var switchLight: ((String, Bool) -> Void)?
    /// A click on the *Snoozed* group's button.
    var chooseSnoozed: (() -> Void)?
    private var foldArrivalPending = true
    private let choose: (SidebarCategory, SidebarVerdict) -> Void

    init(choose: @escaping (SidebarCategory, SidebarVerdict) -> Void) {
        self.choose = choose
    }

    /// Takes the report's data. Verdicts move with it, so every category is recomputed.
    /// `arrives` false is a title-bar choice redrawing the same report: the folds' arrival waits
    /// for the next report, so a choice made before the first one cannot decide it from nothing.
    func show(
        resolutions: [Resolution], verifications: [Verification], checked: [String],
        notCompared: [NotCompared] = [],
        palette: IndicatorPalette, showsEmoji: Bool, lightsOff: Set<String> = [],
        checksOff: [String: String] = [:], snoozes: [SnoozeRecord] = [], arrives: Bool = true
    ) {
        sections = Self.sections(
            resolutions: resolutions, verifications: verifications, checked: checked,
            lightsOff: lightsOff, checksOff: checksOff, notCompared: notCompared
        )
        snoozed = SnoozedGroup.from(snoozes, lightsOff: lightsOff)
        self.palette = palette
        self.showsEmoji = showsEmoji
        if arrives, foldArrivalPending {
            foldsArrivedOpen = Self.foldArrivesOpen(sections)
            foldChoices = [:]
            foldArrivalPending = false
        }
    }

    /// The window is coming on screen: the next report decides whether the folds arrive open, and
    /// the last sitting's clicks are forgotten then.
    func awaitArrival() {
        foldArrivalPending = true
    }

    /// Whether `light`'s fold shows its categories: the person's click or a landing when either
    /// happened this sitting, else what every fold arrived as.
    func foldIsOpen(_ light: String) -> Bool {
        foldChoices[light] ?? foldsArrivedOpen
    }

    /// Whether `light`'s switch is on: its categories and its outline heading are shown.
    func isShown(_ light: String) -> Bool {
        !hiddenLights.contains(light)
    }

    /// A switch's click, handed to the window, which saves it and sets `hiddenLights`.
    func setShown(_ light: String, _ shown: Bool) {
        switchLight?(light, shown)
    }

    /// The section label's words: the light's name, and "hidden" beside it while its switch is
    /// off, so a filtered column never reads as a quiet one.
    nonisolated static func sectionTitle(_ section: SidebarSection) -> String {
        section.isHidden ? section.label + " · " + "hidden" : section.label
    }

    /// What VoiceOver hears on a section label with a switch.
    nonisolated static func switchAccessibilityLabel(_ section: SidebarSection) -> String {
        "Show \(section.label)"
    }

    /// The light sections the column draws, then *Requirements*: split so the *Snoozed* group
    /// goes between them whether or not *Requirements* is drawn.
    var lightSections: [SidebarSection] {
        visibleSections.filter(\.hasSwitch)
    }
    var requirementSections: [SidebarSection] {
        visibleSections.filter { !$0.hasSwitch }
    }

    /// A fold line's click, which opens or closes that light's fold only.
    func toggleFold(_ light: String) {
        foldChoices[light] = !foldIsOpen(light)
    }

    /// Opens the fold `category` is in, so a landing from the status menu selects a row whose
    /// category the column shows. True when the category is folded. Only its own light's fold
    /// opens.
    @discardableResult
    func revealFolded(_ category: String) -> Bool {
        guard let pill = foldRows.first(where: { $0.category.rawValue == category }) else {
            return false
        }
        foldChoices[pill.category.light] = true
        return true
    }

    /// Whether a category goes behind its light's fold: no row of it can ever block
    /// (`SidebarCategory.canBlockALight`). One drawn blocking anyway stays among its light's
    /// categories above the fold line, because a fold must never hide a failing category.
    nonisolated static func folds(_ pill: SidebarPill) -> Bool {
        !pill.category.canBlockALight && pill.verdict.outline != .solid
    }

    /// Open when nothing in the column blocks, closed when anything does, for every light's
    /// fold alike: with no failing category the quiet ones are all there is to read, and with
    /// one anywhere they are in the way of it. Counted over every light, so a light's fold does
    /// not arrive open between the categories of a light that is failing.
    nonisolated static func foldArrivesOpen(_ sections: [SidebarSection]) -> Bool {
        !sections.flatMap(\.rows).contains { $0.verdict.outline == .solid }
    }

    /// Every category behind any light's fold, whatever the title bar hides.
    var foldRows: [SidebarPill] {
        sections.flatMap(\.rows).filter(Self.folds)
    }

    /// The fold line's first line: how many categories are behind it and why they are together.
    /// Short, because a category is `sidebarPillWidth` wide and the line truncates rather than wraps.
    nonisolated static func foldLabel(count: Int) -> String {
        localized("\(count) more, good to know")
    }

    /// The fold line's second line: what `folded`, one section's drawn quiet categories, holds,
    /// counted the way their own summaries count, so opening it never shows a number the line
    /// did not.
    nonisolated static func foldSummary(_ folded: [SidebarPill]) -> String {
        var optional = 0, waiting = 0, snoozed = 0, fine = 0
        var anyClean = false
        for pill in folded {
            switch pill.verdict {
            case .optional(let count): optional += count
            case .waiting(let count): waiting += count
            case .confirmed(let count): fine += count
            case .clean: anyClean = true
            case .snoozed(let count): snoozed += count
            case .blocking, .notChecked, .switchedOff: break
            }
        }
        // Each nonzero count in words, in the order the verdicts rank.
        let parts = [
            optional > 0 ? SidebarVerdict.optional(optional).summary : nil,
            waiting > 0 ? SidebarVerdict.waiting(waiting).summary : nil,
            snoozed > 0 ? SidebarVerdict.snoozed(snoozed).summary : nil,
            fine > 0 ? SidebarVerdict.confirmed(fine).summary : nil,
        ].compactMap { $0 }
        if !parts.isEmpty { return parts.joined(separator: ", ") }
        return anyClean ? SidebarVerdict.clean.summary : SidebarVerdict.notChecked.summary
    }

    /// What VoiceOver hears on `section`'s fold line: the section, the line's words, its counts
    /// and whether it is open.
    func foldAccessibilityLabel(_ section: SidebarSection) -> String {
        let state = foldIsOpen(section.light) ? localized("expanded") : localized("collapsed")
        let label = Self.foldLabel(count: section.folded.count)
        return "\(section.label), \(label), \(Self.foldSummary(section.folded)), \(state)"
    }

    /// What the column draws: each light's section with its unfolded categories in `rows` and
    /// its quiet ones in `folded`, both after the title bar's *Hide*. A section left with
    /// nothing in either goes, because a section label over nothing would read as a light with
    /// no categories rather than as categories set aside. No section holds another light's
    /// category: the fold is inside the section, not a group of its own. A light whose switch is
    /// off keeps its section, empty and marked hidden, whatever the title bar hides, because the
    /// switch on its label is the only way back.
    var visibleSections: [SidebarSection] {
        sections.compactMap { section in
            if section.hasSwitch && hiddenLights.contains(section.light) {
                return SidebarSection(
                    light: section.light, label: section.label, rows: [], isHidden: true
                )
            }
            let drawn = section.rows.filter(isDrawn)
            let rows = drawn.filter { !Self.folds($0) }
            let folded = drawn.filter(Self.folds)
            guard !rows.isEmpty || !folded.isEmpty else { return nil }
            return SidebarSection(
                light: section.light, label: section.label, rows: rows, folded: folded
            )
        }
    }

    /// Whether the title bar leaves this category drawn, above its section's fold line or
    /// behind it.
    private func isDrawn(_ pill: SidebarPill) -> Bool {
        guard hidesQuiet else { return true }
        return !Self.hiddenWhenQuiet(pill.verdict) && !(hidesOptional && pill.verdict.outline == .dashed)
    }

    /// Whether *Hide* takes this verdict's category out of the column: every verdict drawn with no
    /// outline - nothing to do, fine, waiting, switched off - except *not checked*. Solid (a light
    /// fails over it) and dashed (optional work) stay, because those are where the work is, and
    /// *not checked* stays because it is unknown, not nothing to do: hiding it would make a
    /// category nobody measured look clean. A check the person switched off is their choice, and
    /// goes like a light switched off does.
    nonisolated static func hiddenWhenQuiet(_ verdict: SidebarVerdict) -> Bool {
        if case .notChecked = verdict { return false }
        return verdict.outline == .none
    }

    /// A click. Every category answers one, including those with nothing to jump to: a disabled
    /// control answers "what does this even mean" with silence, and that is the question
    /// somebody has precisely when a category is empty.
    func select(_ pill: SidebarPill) {
        choose(pill.category, pill.verdict)
    }

    /// The *Snoozed* group's click.
    func selectSnoozed() {
        chooseSnoozed?()
    }

    /// The *Snoozed* group's second line, with the emoji when the setting has it.
    func snoozedLine(_ group: SnoozedGroup, now: Date = Date()) -> String {
        (showsEmoji ? SidebarVerdict.snoozed(0).emoji + " " : "") + group.summary(now: now)
    }

    /// The category's second line. The emoji sits with the verdict, not with the label: leading the
    /// row with it put two glyphs beside every system icon, one naming the subject and one the
    /// verdict, and the pair read as decoration rather than as two facts.
    func summaryLine(for pill: SidebarPill) -> String {
        (showsEmoji ? pill.verdict.emoji + " " : "") + pill.summary
    }

    /// Every category, grouped under the light that owns it, in `LIGHT_ORDER`.
    ///
    /// No category of a light that is on is dropped, except one that `appearsOnlyWithRows` and
    /// has none: a manager's category on a Mac without that manager. A category with neither a finding nor a
    /// confirmation is shown grayed as `notChecked`, because its absence and its emptiness look
    /// identical otherwise - and the point of the column is that the same rows sit in the same
    /// places every time. A row that vanishes when it has nothing to say makes the list move
    /// under the reader. A light in `lightsOff` has no section label at all: it was not asked for, so
    /// its categories would read as unexamined work rather than as a choice.
    nonisolated static func sections(
        resolutions: [Resolution], verifications: [Verification], checked: [String] = [],
        lightsOff: Set<String> = [], checksOff: [String: String] = [:],
        notCompared: [NotCompared] = []
    ) -> [SidebarSection] {
        // Lights first in their canonical order, then requirements last. They belong to no light
        // and are almost never acted on — everything here passes on a working machine — so the
        // most prominent slot is the wrong place for them.
        let groups = StatusStore.lightOrder.filter { !lightsOff.contains($0) }
            + [SidebarCategory.prerequisite]
        return groups.map { light in
            let label = sectionLabel(for: light)
            // Each category this light owns, in declaration order, with its verdict and the
            // tools its dimmed heading counts.
            // A category that appears only with rows is left out when it has none.
            let rows = SidebarCategory.allCases
                .filter { $0.light == light }
                .filter { category in
                    !category.appearsOnlyWithRows
                        || resolutions.contains { $0.category == category.rawValue }
                        || verifications.contains { $0.category == category.rawValue }
                }
                .map { category in
                    SidebarPill(
                        category: category,
                        verdict: verdict(
                            for: category, resolutions, verifications, checked,
                            checksOff: checksOff
                        ),
                        section: label,
                        notCompared: notCompared.filter { $0.category == category.rawValue }
                            .reduce(0) { $0 + $1.count }
                    )
                }
            return SidebarSection(light: light, label: label, rows: rows)
        }
    }

    nonisolated static func sectionLabel(for light: String) -> String {
        // Short enough for the column. "What downtimer needs" said it better and did not fit.
        light == SidebarCategory.prerequisite ? "Requirements" : LightLabels.title(for: light)
    }

    nonisolated static func verdict(
        for category: SidebarCategory,
        _ resolutions: [Resolution],
        _ verifications: [Verification],
        _ checked: [String] = [],
        checksOff: [String: String] = [:]
    ) -> SidebarVerdict {
        let owned = resolutions.filter { $0.category == category.rawValue }
        let confirmed = verifications
            .filter { $0.category == category.rawValue }
            .reduce(0) { $0 + $1.count }
        // A snoozed finding is neither: listed and counted as work nowhere, which is what the
        // operator asked for by snoozing it, and read as *snoozed* below.
        let blocking = owned.filter { $0.failsLightNow }.reduce(0) { $0 + max($1.count, 1) }
        if blocking > 0 {
            return .blocking(blocking)
        }
        // Only work counts as optional. A finding with nothing to do now stays listed in the
        // outline, and the button says so rather than inviting a click that leads to waiting.
        let optional = owned.filter { $0.countsAsWork }.reduce(0) { $0 + max($1.count, 1) }
        if optional > 0 {
            return .optional(optional)
        }
        // What is left of `owned` is snoozed or waiting, neither work nor examined-and-clean.
        // Snoozed first: the operator's own decision is what the category must not hide, and
        // the *Snoozed* group's end times are where it points.
        let snoozed = owned.filter(\.snoozed).reduce(0) { $0 + max($1.count, 1) }
        if snoozed > 0 {
            return .snoozed(snoozed)
        }
        if !owned.isEmpty {
            return .waiting(owned.reduce(0) { $0 + max($1.count, 1) })
        }
        if confirmed > 0 {
            return .confirmed(confirmed)
        }
        // Empty means two different things, and only the daemon knows which: it examined this
        // and found nothing, or it never looked. Reporting the first as the second labels good
        // news as ignorance, which is what "😴 Tooling — nothing checked" was doing while every
        // dependency passed.
        if checked.contains(category.rawValue) { return .clean }
        // Unexamined because a setting says so, or because the check could not look.
        return checksOff[category.rawValue].map { .switchedOff($0) } ?? .notChecked
    }

    /// The row a category's button should reveal: its first finding, or its confirmed group.
    /// Where a click on this category should land.
    ///
    /// The blocking finding first, and then its first item — because the category that was clicked
    /// says `1 to fix`, and landing anywhere else answers a question nobody asked. Taking the
    /// category's *first* finding was the bug: a category emits several rows, the report is
    /// sorted cheapest-first across all of them, so a click on `Git repos — 1 to fix` could
    /// select an optional row further down the list and read as arbitrary.
    ///
    /// The item rather than the finding header, when there is one, because the finding is a
    /// category and the item is the repo: the thing somebody clicked through to go and look at.
    nonisolated static func target(
        for category: SidebarCategory, in tree: [OutlineNode]
    ) -> OutlineNode? {
        // Every finding listed, the waiting ones under *Checked* included.
        let findings = OutlineNode.listedFindings(in: tree)
            .filter { $0.category == category.rawValue }
        // Blocking outranks optional; within either, the report's own cheapest-first order holds.
        // The finding heading rather than its first item: its pane is the whole account of the
        // check, the same place the status menu's entry for the finding lands.
        if let chosen = findings.first(where: { $0.blocksLight }) ?? findings.first {
            return .finding(chosen)
        }
        for node in tree {
            if case .confirmed(_, let groups, _) = node,
               let match = groups.first(where: { $0.category == category.rawValue }) {
                return .verified(match)
            }
        }
        // A category whose only rows are what was not compared lands on its dimmed heading.
        for node in tree {
            if case .light(_, _, _, let notCompared) = node,
               let match = notCompared.first(where: { $0.category == category.rawValue }) {
                return .notCompared(match)
            }
        }
        return nil
    }
}

/// The window's fixed dimensions, exposed so the arithmetic that has to add up is testable.
///
/// These were three literals in three places, and the layout broke because adding the sidebar
/// changed what the width had to accommodate while the width stayed where it was.
enum ResolutionWindowMetrics {
    /// A category's width: the longest verdict line ("🤷 15 optional · 71 not compared", which
    /// clipped at 152pt) beside a 16pt icon, untruncated, with room for three-digit counts.
    /// Wrapping is what made the rows different heights, which read as broken rather than as
    /// emphasis; `LayoutTests` fails on any category's line that would truncate.
    static let sidebarPillWidth: CGFloat = 216
    /// The overlay scroller's width (`NSScroller.scrollerWidth`, 17pt): kept clear on the
    /// column's trailing edge, because the overlay scroller is drawn over whatever is there.
    static let sidebarScrollerGutter: CGFloat = 17
    static let sidebarWidth: CGFloat = sidebarPillWidth + sidebarScrollerGutter
    /// One row per category, so a fixed height keeps the column even whatever a label does.
    static let sidebarRowHeight: CGFloat = 38
    /// *Needs fixing*, *Where* and *Command to copy*. *Where* is 200 since 2026-12-27, 240
    /// before: a path is cut at any width, and the command is what the window is for.
    static let columnWidths: [CGFloat] = [330, 200, 260]
    /// The outline's three columns beside the sidebar, with the inset style's padding and the
    /// 17pt between columns, which `testTheDefaultWidthFitsTheColumnsBesideTheSidebar` measures
    /// on a real outline. 1140 since 2026-12-27: at 1120 the sum left those out, and the outline
    /// was 896pt in an 839pt clip view, so *Command to copy* was cut at the right edge.
    static let defaultContentWidth: CGFloat = 1140
    /// The five buttons at their widest titles side by side beside the sidebar, which
    /// `testTheMeasuredButtonRowFitsAtTheMinimumWidth` adds up (999.5 since *Open App* sits
    /// beside *Copy Remove Command* and the trailing slot counts *Copy Full Removal*), and
    /// four sidebars' width, so the sidebar stays navigation rather than content
    /// (`testTheSidebarIsNarrowEnoughToBeChrome`): 1000 since 2026-12-18, 940 before.
    static let minimumContentWidth: CGFloat = 1000
}

/// System icons for the sidebar, read from disk rather than shipped as assets.
///
/// `NSWorkspace.icon(forFile:)` returns the icon the user already associates with the thing, and
/// it follows the OS through a redesign — a Tahoe icon becomes whatever the next release draws
/// without anything here changing. A missing app yields nil and the row simply has no icon,
/// which is why every lookup is optional rather than falling back to a generic glyph.
enum SidebarIcons {
    /// 16pt: the row is two lines of menu-sized text, so anything larger crowds the label.
    static let side: CGFloat = 16

    static func icon(for category: SidebarCategory) -> NSImage? {
        let image: NSImage?
        if category.usesFolderIcon {
            image = NSWorkspace.shared.icon(for: .folder)
        } else if let path = category.iconPath, FileManager.default.fileExists(atPath: path) {
            image = NSWorkspace.shared.icon(forFile: path)
        } else {
            image = nil
        }
        image?.size = NSSize(width: side, height: side)
        return image
    }

    /// The icon for one app, for the rows under a verified group. Falls back to nil rather than a
    /// generic bundle glyph: an icon that is the same for every row conveys nothing.
    static func appIcon(atPath path: String) -> NSImage? {
        guard !path.isEmpty, FileManager.default.fileExists(atPath: path) else { return nil }
        let image = NSWorkspace.shared.icon(forFile: path)
        image.size = NSSize(width: side, height: side)
        return image
    }
}

/// How a sidebar category is outlined. A shape, so it states the verdict with no color at all.
enum SidebarOutline: Equatable {
    case none
    case solid
    case dashed

    /// The dash pattern for the category's `StrokeStyle`, or nil for a continuous line. Long enough
    /// dashes to read as deliberate at 1.5pt on a 38pt row, not as a rendering fault.
    var dashPattern: [CGFloat]? {
        self == .dashed ? [4, 3] : nil
    }
}
