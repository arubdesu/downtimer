import AppKit

/// Renders the three-square menubar icon.
///
/// Squares rather than circles, and shape rather than color, both for the same reason: the
/// verdict is boolean, and a boolean should not be encoded in a channel a reader might not have.
/// Red-green is the most common color vision deficiency there is, so a red dot beside a green
/// dot is the one pairing that conveys no information for a large minority of people. A row of
/// filled-or-hollow squares conveys it for everyone, and reads as on/off the way a row of
/// colored lamps does not.
enum IconOrientation: String, CaseIterable {
    case vertical
    case horizontal
}

/// How big the squares are drawn. `IconSize`, app-only, `regular` by default. Decision *A larger
/// icon keeps three squares in the 22pt bar, touching when stacked* has the geometry and why.
enum IconSize: String, CaseIterable {
    /// 5pt squares with 1.5pt gaps, in 18pt of art either way.
    case regular
    /// 7pt squares with 1.5pt gaps in a 24pt row, or 6pt squares touching in an 18pt column.
    case larger
}

/// The numbers one icon is drawn from: a square's side, the gap between squares, the art's
/// length along the row or column, and how far a failing square's fill stops short of its edge.
/// One value per size and orientation, so every case is a row in `of(_:_:)` and a test reads
/// the same numbers the drawing does.
struct IndicatorGeometry: Equatable {
    var squareLength: CGFloat
    var squareGap: CGFloat
    var artLength: CGFloat
    /// Zero unless the squares touch. Where they touch, a failing square's fill would run into a
    /// failing or unknown neighbor's and draw one long bar, so its fill is inset by this much on
    /// every side: its square still touches, and its ink does not.
    var failingSeam: CGFloat

    /// 18pt of art leaves the standard 2pt above and below in the 22pt bar. Across the row, the
    /// bar is as wide as the item needs, so only the column is held to 18pt.
    static func of(_ orientation: IconOrientation, _ size: IconSize) -> IndicatorGeometry {
        switch (size, orientation) {
        case (.regular, _):
            return IndicatorGeometry(squareLength: 5, squareGap: 1.5, artLength: 18, failingSeam: 0)
        case (.larger, .horizontal):
            // 3 × 7 + 2 × 1.5 = 24: the gaps stay 1.5pt, because proportional ones (2.1pt) make
            // 25.2pt and the operator's width is 24.
            return IndicatorGeometry(squareLength: 7, squareGap: 1.5, artLength: 24, failingSeam: 0)
        case (.larger, .vertical):
            // 3 × 6 = 18: the column has no room for a gap, so the squares touch.
            return IndicatorGeometry(squareLength: 6, squareGap: 0, artLength: 18, failingSeam: 0.5)
        }
    }

    var touching: Bool { squareGap == 0 }
}

/// Which colors reinforce the shapes. Color is always redundant here — removing it entirely
/// still leaves the icon readable — so this changes emphasis, never meaning.
enum IndicatorPalette: String, CaseIterable {
    /// Menubar ink for passing, orange for failing. The default.
    ///
    /// Passing uses `labelColor` rather than a hue, because the menubar is translucent and takes
    /// its tint from whatever is behind it — a blue desktop, which is macOS's own default, makes
    /// a blue outline nearly invisible. `labelColor` is the one color the system guarantees
    /// will contrast with the menubar, since menu text has to be legible. Orange for failing is
    /// far from both that ink and from any common desktop tint, and is separable under every
    /// common color vision deficiency; green and red are not.
    case accessible
    /// Green and red, the traffic light's pairing. Familiar, and the pairing most CVD readers
    /// cannot separate, so it is the third choice rather than the default.
    case traffic
    /// No hue at all. What the system's *Differentiate without color* setting forces.
    case monochrome
}

/// What one of the icon's three positions draws. The positions never move: Apple is always
/// first and third-party always last, so a person who learned the icon reads it the same way
/// whichever of the middle's three shapes is there.
enum IndicatorSlot: Equatable {
    /// A light's verdict, as a square.
    case light(LightState)
    /// Setup is incomplete (`ToolProbe.Result.drawsTriangle`). A triangle, because it is not a
    /// verdict, and a square would read as one. Decision *A setup state may take a shape
    /// other than a square*.
    case setup
    /// Nothing: the Git light is off and setup is complete.
    case empty

    /// The middle position: the triangle while setup is incomplete, else the Git light when it
    /// is on, else nothing. Static and pure, so which shape appears is answerable in a test.
    static func layout(
        states: [LightState], gitEnabled: Bool, setupIncomplete: Bool
    ) -> [IndicatorSlot] {
        let padded = states + Array(repeating: LightState.unknown, count: max(0, 3 - states.count))
        let middle: IndicatorSlot = setupIncomplete
            ? .setup : (gitEnabled ? .light(padded[1]) : .empty)
        return [.light(padded[0]), middle, .light(padded[2])]
    }
}

enum StatusIndicatorImage {
    /// The squares' geometry for each size and orientation is `IndicatorGeometry.of`.
    private static let crossAxisPadding: CGFloat = 2
    /// Enough rounding to soften the corners without rounding away into a circle at 5pt. The
    /// same at every size: it is a point measure of softness, not a proportion.
    private static let cornerRadius: CGFloat = 1.2
    /// The outline weight for a passing square. Heavy relative to a 5pt square on purpose: the
    /// menubar is translucent and tints itself from the desktop behind it, so a hairline outline
    /// in a hue close to that tint disappears. At 1.4pt of a 5pt square the ring is a third of
    /// the shape and reads as a deliberate outline rather than an edge. Kept at 1.4pt on a
    /// larger square, which leaves more of the inside clear, so hollow reads more plainly.
    private static let outlineWidth: CGFloat = 1.4
    /// Drawn under a passing square's outline so the shape has its own ground to sit on rather
    /// than borrowing whatever is behind the menubar. Faint enough not to read as filled — which
    /// is the failing state — but enough to survive a desktop the same hue as the outline.
    private static let passFillAlpha: CGFloat = 0.22
    /// The outline weight for an unknown square, thinner so its diagonal split has room.
    private static let unknownOutlineWidth: CGFloat = 0.7
    /// How far a checking square's verdict fades at the peak of its flash: not to nothing, so a
    /// failing light still shows through while it is re-checked.
    private static let checkingVerdictFade: CGFloat = 0.8

    /// True when the system asks for shapes to convey meaning on their own. This icon always
    /// obeys that, so the setting only drains the color that was already redundant.
    static var differentiateWithoutColor: Bool {
        NSWorkspace.shared.accessibilityDisplayShouldDifferentiateWithoutColor
    }

    static func effectivePalette(_ requested: IndicatorPalette) -> IndicatorPalette {
        differentiateWithoutColor ? .monochrome : requested
    }

    /// A failing square is filled and a passing one is hollow, which puts the visual weight on
    /// the one that wants attention. Unknown (broken, or no verdict) is split corner to corner,
    /// half filled, in menubar ink in every palette: its shape differs from both of the others,
    /// so it survives *Differentiate without color*, and its ink is no palette's failing hue.
    static func color(for state: LightState, palette: IndicatorPalette) -> NSColor {
        switch (palette, state) {
        case (_, .unknown): return .labelColor
        case (.monochrome, _): return .labelColor
        case (.traffic, .pass): return .systemGreen
        case (.traffic, .fail): return .systemRed
        case (.accessible, .pass): return .labelColor
        case (.accessible, .fail): return .systemOrange
        }
    }

    static func imageSize(orientation: IconOrientation, size: IconSize = .regular) -> NSSize {
        let geometry = IndicatorGeometry.of(orientation, size)
        let crossLength = geometry.squareLength + crossAxisPadding * 2
        return orientation == .vertical
            ? NSSize(width: crossLength, height: geometry.artLength)
            : NSSize(width: geometry.artLength, height: crossLength)
    }

    /// Where square `index` sits. Pure and exposed so the clipping question — does anything this
    /// draws fall outside the image — is answerable in a test rather than by eye.
    static func indicatorRect(
        index: Int, orientation: IconOrientation, size: IconSize = .regular
    ) -> NSRect {
        let geometry = IndicatorGeometry.of(orientation, size)
        let side = geometry.squareLength
        let stackLength = side * 3 + geometry.squareGap * 2
        let imageSize = imageSize(orientation: orientation, size: size)
        // Center the stack on the long axis so both orientations sit optically centered. Every
        // case fills its art exactly today, so the inset is zero; it stays for a future size.
        let leadingInset = (geometry.artLength - stackLength) / 2
        let offset = leadingInset + CGFloat(index) * (side + geometry.squareGap)
        let origin: NSPoint
        switch orientation {
        case .vertical:
            // Index 0 is the top square, but AppKit's origin is bottom-left.
            origin = NSPoint(x: crossAxisPadding, y: imageSize.height - offset - side)
        case .horizontal:
            origin = NSPoint(x: offset, y: crossAxisPadding)
        }
        return NSRect(origin: origin, size: NSSize(width: side, height: side))
    }

    static func make(
        states: [LightState],
        orientation: IconOrientation,
        size: IconSize = .regular,
        palette: IndicatorPalette = .accessible,
        highlight: LightAnimator.Highlight? = nil
    ) -> NSImage {
        make(
            slots: states.prefix(3).map { IndicatorSlot.light($0) }, orientation: orientation,
            size: size, palette: palette, highlight: highlight
        )
    }

    static func make(
        slots: [IndicatorSlot],
        orientation: IconOrientation,
        size: IconSize = .regular,
        palette: IndicatorPalette = .accessible,
        highlight: LightAnimator.Highlight? = nil
    ) -> NSImage {
        let resolved = effectivePalette(palette)
        let seam = IndicatorGeometry.of(orientation, size).failingSeam
        let image = NSImage(size: imageSize(orientation: orientation, size: size), flipped: false) { _ in
            for (index, slot) in slots.prefix(3).enumerated() {
                let rect = indicatorRect(index: index, orientation: orientation, size: size)
                guard case .light(let state) = slot else {
                    if slot == .setup { drawSetup(in: rect) }
                    continue
                }
                let phase = CGFloat(highlight?.index == index ? (highlight?.phase ?? 0) : 0)
                // Checking flashes hollow: the verdict fades and a hollow outline rises over it.
                // At phase 0 this is the idle icon exactly, so the animation starting and
                // stopping is a fade rather than a jump.
                NSGraphicsContext.current?.saveGraphicsState()
                NSGraphicsContext.current?.cgContext.setAlpha(1 - checkingVerdictFade * phase)
                draw(state: state, in: rect, palette: resolved, failingSeam: seam)
                NSGraphicsContext.current?.restoreGraphicsState()
                guard phase > 0 else { continue }
                // labelColor, not literal white: white is invisible against a light menubar.
                NSColor.labelColor.withAlphaComponent(phase).setStroke()
                let outline = rounded(rect.insetBy(dx: outlineWidth / 2, dy: outlineWidth / 2))
                outline.lineWidth = outlineWidth
                outline.stroke()
            }
            return true
        }
        // Not a template image: macOS would flatten the fill/outline distinction into one tint.
        image.isTemplate = false
        image.accessibilityDescription = accessibilityDescription(slots: slots)
        return image
    }

    /// The setup triangle: an outline in menubar ink, point up, inside the square's footprint.
    /// Hollow and in no palette hue on purpose: it asks for a step rather than for attention, so
    /// it takes the weight of a passing square rather than a failing one.
    static func setupPath(in rect: NSRect) -> NSBezierPath {
        let inset = rect.insetBy(dx: outlineWidth / 2, dy: outlineWidth / 2)
        let path = NSBezierPath()
        path.move(to: NSPoint(x: inset.minX, y: inset.minY))
        path.line(to: NSPoint(x: inset.maxX, y: inset.minY))
        path.line(to: NSPoint(x: inset.midX, y: inset.maxY))
        path.close()
        path.lineJoinStyle = .round
        path.lineWidth = outlineWidth
        return path
    }

    private static func drawSetup(in rect: NSRect) {
        NSColor.labelColor.setStroke()
        setupPath(in: rect).stroke()
    }

    /// Shape shows the verdict; color only reinforces it. Filled means a failing check, which
    /// is the one worth drawing the eye, and hollow means nothing to do.
    ///
    /// `failingSeam` is non-zero only where the squares touch: a failing square's fill then stops
    /// that far inside its edge, so two failing squares, or a failing square over an unknown
    /// one whose filled half reaches its top edge, stay two shapes rather than one bar. Passing
    /// and unknown squares need no seam, because their outline sits against a clear inside.
    private static func draw(
        state: LightState, in rect: NSRect, palette: IndicatorPalette, failingSeam: CGFloat = 0
    ) {
        let tint = color(for: state, palette: palette)
        switch state {
        case .fail:
            tint.setFill()
            rounded(rect.insetBy(dx: failingSeam, dy: failingSeam)).fill()
        case .pass:
            tint.withAlphaComponent(passFillAlpha).setFill()
            rounded(rect).fill()
            tint.setStroke()
            let outline = rounded(rect.insetBy(dx: outlineWidth / 2, dy: outlineWidth / 2))
            outline.lineWidth = outlineWidth
            outline.stroke()
        case .unknown:
            // The upper-left half filled, split on the diagonal: not hollow (passing) and not
            // filled (failing), and the same shape as its menu glyph, ◩. Its outline is half a
            // passing square's weight, because at 5pt the full weight leaves too little inside
            // for the split to read.
            tint.setStroke()
            let outline = rounded(rect.insetBy(dx: unknownOutlineWidth / 2, dy: unknownOutlineWidth / 2))
            outline.lineWidth = unknownOutlineWidth
            outline.stroke()
            NSGraphicsContext.current?.saveGraphicsState()
            rounded(rect).addClip()
            let half = NSBezierPath()
            half.move(to: NSPoint(x: rect.minX, y: rect.minY))
            half.line(to: NSPoint(x: rect.minX, y: rect.maxY))
            half.line(to: NSPoint(x: rect.maxX, y: rect.maxY))
            half.close()
            tint.setFill()
            half.fill()
            NSGraphicsContext.current?.restoreGraphicsState()
        }
    }

    private static func rounded(_ rect: NSRect) -> NSBezierPath {
        NSBezierPath(roundedRect: rect, xRadius: cornerRadius, yRadius: cornerRadius)
    }

    /// The same verdict as a text glyph, for the menu rows.
    ///
    /// Deliberately the same language as the icon: hollow for passing, filled for failing,
    /// split on the diagonal for no verdict. Emoji cannot do this — a 🟢 beside a 🔴 is color
    /// and nothing else, it ignores both the palette preference and the system's *Differentiate
    /// without color*, and it renders at whatever size and hue the font vendor chose.
    static func marker(for state: LightState) -> String {
        switch state {
        case .pass: return "\u{25A1}"  // WHITE SQUARE — hollow, nothing to do
        case .fail: return "\u{25A0}"  // BLACK SQUARE — filled, wants attention
        case .unknown: return "\u{25E9}"  // SQUARE WITH UPPER LEFT DIAGONAL HALF BLACK
        }
    }

    /// The menu row's glyph for the setup state, in the same language as the icon.
    static let setupMarker = "\u{25B3}"  // WHITE UP-POINTING TRIANGLE

    static func accessibilityDescription(slots: [IndicatorSlot]) -> String {
        // compactMap: an empty position is not read out at all.
        let words = slots.prefix(3).compactMap { slot -> String? in
            switch slot {
            case .light(.pass): return "pass"
            case .light(.fail): return "fail"
            case .light(.unknown): return "unknown"
            case .setup: return "setup incomplete"
            case .empty: return nil
            }
        }
        return "Downtimer: " + words.joined(separator: ", ")
    }
}
