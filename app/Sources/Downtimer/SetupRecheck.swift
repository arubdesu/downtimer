import Foundation

/// A Setup step completing re-runs the lights it feeds, under decision *Setup is five steps in
/// the order each one can be done, and each missing step has an action*, amended 2026-12-27.
///
/// On a VM on 2026-12-27 the lights ran during Setup, before osquery, the macadmins extension and
/// AutoPkg were installed, and kept those answers after they were: *SOFA not checked (osqueryi,
/// macadmins_extension missing)* and *autopkg missing* stayed in the menu until each agent's next
/// run, up to three hours and a random start delay later. The app already takes a probe on every
/// refresh and every menu open, so it sees each step arrive and starts the lights it feeds, as
/// *Run all checks* does: without the start delay.
enum SetupRecheck {
    /// The steps one probe found arrived since the previous one, by name, and the enabled lights
    /// they feed, in square order.
    struct Arrivals: Equatable {
        var names: [String] = []
        var lights: [String] = []
    }

    /// The lights whose answer changes when the step's tool arrives. The Command Line Tools give
    /// the Git light its git, and their install is what the Apple light's software update scan
    /// listed while it ran. osquery is read by the Apple light's SOFA comparison and the
    /// third-party light's usage, munki and out-of-scope reads (`dependencies.COVERAGE`).
    static func lights(fedBy milestone: SetupProgress.Milestone) -> Set<String> {
        switch milestone {
        case .commandLineTools: return ["apple", "git"]
        case .autopkg: return ["thirdparty"]
        case .checksRun: return Set(StatusStore.lightOrder)
        case .osquery: return ["apple", "thirdparty"]
        case .sofa: return ["apple"]
        }
    }

    /// True when the previous probe found no interpreter and this one finds it: the moment
    /// checks can first run. An unprobed previous result is not a missing one.
    static func interpreterArrived(previous: ToolProbe.Result, current: ToolProbe.Result) -> Bool {
        previous.interpreterMissing && !current.interpreterMissing
            && current.findings.contains {
                $0.tool.requiredBy == ToolProbe.pythonRequiredBy && $0.isPresent
            }
    }

    /// What arrived between two probes. A tool arrives when the previous probe found it missing
    /// at the same path and this one finds it present: a path that changed is a preference
    /// somebody edited, and a changed setting never starts a run. The Command Line Tools arrive
    /// when their git appears (`commandLineToolsGit`), and the recipe repos when AutoPkg was
    /// present with one missing and now has both. Nothing arrives while the interpreter is
    /// missing, since no check can run, and an unprobed previous result has nothing missing, so a
    /// launch starts nothing here.
    static func arrivals(
        previous: ToolProbe.Result, current: ToolProbe.Result, enabled: [String]
    ) -> Arrivals {
        guard !current.interpreterMissing else { return Arrivals() }
        var arrived: [SetupProgress.Milestone] = []
        for milestone in SetupProgress.Milestone.allCases {
            guard let name = milestone.toolName else {
                if previous.commandLineToolsGit == false, current.commandLineToolsGit == true {
                    arrived.append(milestone)
                }
                continue
            }
            if name == "managed_python3" {
                // The interpreter keeps the rule it had before this amendment: found where none
                // was, whatever path a preference names.
                if interpreterArrived(previous: previous, current: current) {
                    arrived.append(milestone)
                }
                continue
            }
            guard let before = previous.findings.first(where: { $0.tool.name == name }),
                  let now = current.findings.first(where: { $0.tool.name == name }),
                  !before.isPresent, now.isPresent, before.path == now.path
            else { continue }
            arrived.append(milestone)
        }
        var names = arrived.map { SetupSteps.name($0) }
        var fed = arrived.reduce(into: Set<String>()) { $0.formUnion(lights(fedBy: $1)) }
        let autopkgPresent = current.findings.contains {
            $0.tool.name == "autopkg" && $0.isPresent
        }
        if previous.recipeReposMissing, !current.recipeReposMissing, autopkgPresent {
            names.append(localized("AutoPkg's recipe repos"))
            fed.insert("thirdparty")
        }
        return Arrivals(names: names, lights: enabled.filter { fed.contains($0) })
    }

    /// How long a light waits after an arrival before its run starts, so tools that land together
    /// (AutoPkg's recipe repos and its first install, osquery then its extension) start one run.
    static let settleDelay: TimeInterval = 5
    /// The shortest gap between two re-checks of one light that this starts, so a tool whose
    /// presence flaps between probes cannot start a run on every refresh.
    static let minimumSpacing: TimeInterval = 120
    /// How long to wait before looking again at a light still running when its turn came.
    static let busyRetry: TimeInterval = 15

    /// The re-checks waiting and running, and when each light's last one started.
    struct Queue: Equatable {
        /// Light to the step names it waits to be re-checked for.
        private(set) var pending: [String: [String]] = [:]
        /// Light to the step names its running re-check was started for.
        private(set) var running: [String: [String]] = [:]
        private(set) var lastStarted: [String: Date] = [:]

        var isEmpty: Bool { pending.isEmpty }

        mutating func add(_ arrivals: Arrivals) {
            for light in arrivals.lights where StatusStore.lightOrder.contains(light) {
                for name in arrivals.names where !(pending[light] ?? []).contains(name) {
                    pending[light, default: []].append(name)
                }
            }
        }

        /// The lights to start now, in square order, and how long until the ones left should be
        /// looked at again, nil when none are left. A light is started when it is not running and
        /// its last re-check here started at least `minimumSpacing` ago. Started lights move to
        /// `running`, so the menu still says why until their run ends.
        mutating func take(
            busy: Set<String>, now: Date
        ) -> (launch: [String], retryAfter: TimeInterval?) {
            var launch: [String] = []
            var waits: [TimeInterval] = []
            // Square order, so the lights start as they are drawn; `add` takes only light keys.
            for light in StatusStore.lightOrder {
                guard let names = pending[light] else { continue }
                if busy.contains(light) {
                    waits.append(SetupRecheck.busyRetry)
                    continue
                }
                let since = lastStarted[light].map { now.timeIntervalSince($0) }
                if let since, since < SetupRecheck.minimumSpacing {
                    waits.append(SetupRecheck.minimumSpacing - since)
                    continue
                }
                launch.append(light)
                pending[light] = nil
                running[light] = names
                lastStarted[light] = now
            }
            return (launch, waits.min().map { max($0, SetupRecheck.settleDelay) })
        }

        /// Forgets the running re-checks whose light no longer runs.
        mutating func settle(busy: Set<String>) {
            running = running.filter { busy.contains($0.key) }
        }

        /// The menu's words for a light waiting or running for a step, nil for any other light.
        func note(for light: String) -> String? {
            guard let names = running[light] ?? pending[light], !names.isEmpty else { return nil }
            return SetupRecheck.note(names: names)
        }
    }

    /// "re-checking now that Setup added osquery and the macadmins extension".
    static func note(names: [String]) -> String {
        let list = names.count == 1 ? names[0]
            : names.dropLast().joined(separator: ", ") + " and " + names[names.count - 1]
        return localized("re-checking now that Setup added \(list)")
    }
}
