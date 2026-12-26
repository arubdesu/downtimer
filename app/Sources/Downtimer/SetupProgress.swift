import AppKit

/// The status menu's setup bar: five milestones from a raw install, in the order a person can
/// add them, each segment the same width whatever it unlocks, and the Git light as a notch outside
/// the bar that never counts toward complete, because a person who never wants it has finished.
///
/// The order is decision *Setup is five steps in the order each one can be done, and each
/// missing step has an action*: the Command Line Tools, whose git AutoPkg's `repo-add` and the
/// Git light need; AutoPkg, which runs on its own bundled Python, complete once the recipe repos
/// that check it and MacAdmins Python are added; MacAdmins Python, which every check runs under;
/// then osquery and the macadmins extension, which AutoPkg installs.
/// `SetupSteps` holds each step's action.
///
/// `state(probe:gitEnabled:gitHasRun:)` decides everything a reader sees and draws nothing, so a
/// test asserts the segments and the caption without a menu; `image(for:size:)` draws that state
/// and `menuView(for:)` puts it under the *Setup* row. No palette hue: filled segments use
/// `labelColor`, like the triangle, because setup is not a verdict.
enum SetupProgress {
    enum Milestone: CaseIterable, Equatable {
        case commandLineTools, autopkg, checksRun, osquery, sofa

        /// The `ToolProbe.tools` name whose presence fills it; nil for the Command Line Tools,
        /// which `ToolProbe.Result.commandLineToolsGit` answers.
        var toolName: String? {
            switch self {
            case .commandLineTools: return nil
            case .autopkg: return "autopkg"
            case .checksRun: return "managed_python3"
            case .osquery: return "osqueryi"
            case .sofa: return "macadmins_extension"
            }
        }
    }

    /// Unmeasured is its own state, drawn hatched: before the first probe nothing is known, and
    /// an empty segment there would say *missing* about a tool nobody looked for.
    enum SegmentState: Equatable { case filled, empty, unmeasured }

    struct State: Equatable {
        let segments: [SegmentState]
        /// Filled once the Git light is on and has run; outlined otherwise.
        let gitNotchFilled: Bool
        let caption: String
        var filledCount: Int { segments.filter { $0 == .filled }.count }
        /// True when all five are filled: the bar leaves the menu.
        var isComplete: Bool { filledCount == segments.count }
    }

    static func state(probe: ToolProbe.Result, gitEnabled: Bool, gitHasRun: Bool) -> State {
        // A map from each milestone, in order, to what the probe measured for it.
        let segments = Milestone.allCases.map { milestone -> SegmentState in
            let present: Bool?
            if let name = milestone.toolName {
                // AutoPkg fills its segment only once its recipe repos are added too.
                let found = probe.findings.first { $0.tool.name == name }?.isPresent
                present = found.map { $0 && !(milestone == .autopkg && probe.recipeReposMissing) }
            } else {
                present = probe.commandLineToolsGit
            }
            guard let present else { return .unmeasured }
            return present ? .filled : .empty
        }
        return State(
            segments: segments, gitNotchFilled: gitEnabled && gitHasRun,
            caption: caption(segments: segments, probe: probe)
        )
    }

    /// "2 of 5 · Next: MacAdmins Python, so checks run": the count, then the first milestone
    /// measured as missing, with the last run's count where it took one.
    static func caption(segments: [SegmentState], probe: ToolProbe.Result) -> String {
        guard segments.contains(where: { $0 != .unmeasured }) else {
            return localized("Setup not checked yet")
        }
        let filled = segments.filter { $0 == .filled }.count
        let progress = localized("\(filled) of \(segments.count)")
        guard let next = segments.firstIndex(of: .empty) else {
            return segments.contains(.unmeasured)
                ? progress + " · " + localized("the rest not checked yet") : progress
        }
        return progress + " · " + nextStep(Milestone.allCases[next], probe: probe)
    }

    static func nextStep(_ milestone: Milestone, probe: ToolProbe.Result) -> String {
        switch milestone {
        case .checksRun:
            return localized("Next: MacAdmins Python, so checks run")
        case .osquery:
            guard let apps = probe.count(.apps, for: "osqueryi") else {
                return localized("Next: osquery, to read app usage and munki")
            }
            return localized("Next: osquery, to read when \(apps) apps were last used")
        case .sofa:
            return localized("Next: the macadmins extension, to compare macOS with SOFA")
        case .autopkg where probe.recipeReposMissing:
            return localized("Next: AutoPkg's recipe repos, to check AutoPkg and MacAdmins Python")
        case .autopkg:
            guard let apps = probe.count(.apps, for: "autopkg") else {
                return localized("Next: AutoPkg, to check apps against their recipes")
            }
            return localized("Next: AutoPkg, to check \(apps) more apps")
        case .commandLineTools:
            return localized("""
                Next: Command Line Tools, whose git AutoPkg's recipe repos and the Git light need
                """)
        }
    }

    // MARK: - Drawing

    static let barHeight: CGFloat = 8
    static let segmentGap: CGFloat = 3
    /// The notch's width, and the gap that detaches it from the bar.
    static let notchWidth: CGFloat = 10
    static let notchGap: CGFloat = 8

    /// The five segments' rectangles and the notch's, left to right across `width`.
    static func layout(width: CGFloat) -> (segments: [NSRect], notch: NSRect) {
        let count = CGFloat(Milestone.allCases.count)
        let barWidth = width - notchWidth - notchGap
        let segmentWidth = (barWidth - segmentGap * (count - 1)) / count
        // A map from each index to its segment's rectangle.
        let segments = (0..<Milestone.allCases.count).map { index in
            NSRect(
                x: CGFloat(index) * (segmentWidth + segmentGap), y: 0,
                width: segmentWidth, height: barHeight
            )
        }
        return (segments, NSRect(x: width - notchWidth, y: 0, width: notchWidth, height: barHeight))
    }

    /// The bar and the notch. Filled is solid, empty an outline, unmeasured an outline hatched
    /// with diagonals, so the three differ in shape and not only in shade.
    static func image(for state: State, size: NSSize) -> NSImage {
        NSImage(size: size, flipped: false) { _ in
            let rects = layout(width: size.width)
            let ink = NSColor.labelColor
            for (rect, segment) in zip(rects.segments, state.segments) {
                let inset = rect.insetBy(dx: 0.5, dy: 0.5)
                let path = NSBezierPath(roundedRect: inset, xRadius: 2, yRadius: 2)
                switch segment {
                case .filled:
                    ink.setFill()
                    path.fill()
                case .empty:
                    ink.withAlphaComponent(0.55).setStroke()
                    path.stroke()
                case .unmeasured:
                    ink.withAlphaComponent(0.55).setStroke()
                    path.stroke()
                    NSGraphicsContext.saveGraphicsState()
                    path.addClip()
                    let hatch = NSBezierPath()
                    var x = rect.minX - rect.height
                    while x < rect.maxX {
                        hatch.move(to: NSPoint(x: x, y: rect.minY))
                        hatch.line(to: NSPoint(x: x + rect.height, y: rect.maxY))
                        x += 4
                    }
                    hatch.lineWidth = 1
                    hatch.stroke()
                    NSGraphicsContext.restoreGraphicsState()
                }
            }
            let notch = NSBezierPath(
                roundedRect: rects.notch.insetBy(dx: 0.5, dy: 0.5), xRadius: 2, yRadius: 2
            )
            if state.gitNotchFilled {
                ink.setFill()
                notch.fill()
            } else {
                ink.withAlphaComponent(0.55).setStroke()
                notch.stroke()
            }
            return true
        }
    }

    // MARK: - Menu row

    /// The row's width. A menu grows to its widest row, and the view widens with it.
    static let menuWidth: CGFloat = 300
    /// The menu's text inset, so the bar starts under the *Setup* row's marker.
    static let leadingInset: CGFloat = 21
    static let trailingInset: CGFloat = 14

    /// The bar over its caption, sized to fit, for an `NSMenuItem.view`.
    static func menuView(for state: State) -> NSView {
        let container = NSView()
        let bar = NSImageView(
            image: image(
                for: state,
                size: NSSize(width: menuWidth - leadingInset - trailingInset, height: barHeight)
            )
        )
        bar.imageScaling = .scaleNone
        let caption = NSTextField(wrappingLabelWithString: state.caption)
        caption.font = NSFont.menuFont(ofSize: NSFont.smallSystemFontSize)
        caption.textColor = .secondaryLabelColor
        caption.preferredMaxLayoutWidth = menuWidth - leadingInset - trailingInset
        for view in [bar, caption] {
            view.translatesAutoresizingMaskIntoConstraints = false
            container.addSubview(view)
        }
        NSLayoutConstraint.activate([
            bar.topAnchor.constraint(equalTo: container.topAnchor, constant: 4),
            bar.leadingAnchor.constraint(equalTo: container.leadingAnchor, constant: leadingInset),
            bar.heightAnchor.constraint(equalToConstant: barHeight),
            bar.widthAnchor.constraint(equalToConstant: menuWidth - leadingInset - trailingInset),
            caption.topAnchor.constraint(equalTo: bar.bottomAnchor, constant: 4),
            caption.leadingAnchor.constraint(equalTo: bar.leadingAnchor),
            caption.trailingAnchor.constraint(
                lessThanOrEqualTo: container.trailingAnchor, constant: -trailingInset
            ),
            caption.bottomAnchor.constraint(equalTo: container.bottomAnchor, constant: -4),
            container.widthAnchor.constraint(greaterThanOrEqualToConstant: menuWidth),
        ])
        container.frame = NSRect(origin: .zero, size: container.fittingSize)
        container.autoresizingMask = [.width]
        container.setAccessibilityElement(true)
        container.setAccessibilityRole(.progressIndicator)
        container.setAccessibilityLabel(localized("Setup progress: \(state.caption)"))
        return container
    }
}
