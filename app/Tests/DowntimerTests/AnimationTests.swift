import XCTest

@testable import Downtimer

/// The scanning flourish, tested as arithmetic and geometry rather than by eye. What can
/// actually break here is the cycle order, the wrap, and whether anything drawn falls outside
/// the image — and none of those need a menubar to check.
final class LightAnimatorTests: XCTestCase {
    private let allThree = LightAnimator(scanning: [0, 1, 2])

    func testTheSweepRunsLeftToRightAndHoldsEachLight() {
        let indices = (0..<18).map { allThree.highlight(frame: $0)?.index }
        // Six frames per light, in paint order. A sweep that jumped or ran right-to-left would
        // still animate, which is exactly why the order is asserted rather than eyeballed.
        XCTAssertEqual(indices, Array(repeating: 0, count: 6)
            + Array(repeating: 1, count: 6)
            + Array(repeating: 2, count: 6))
    }

    func testTheSweepWrapsBackToTheFirstLight() {
        XCTAssertEqual(allThree.cycleLength, 18)
        XCTAssertEqual(allThree.highlight(frame: 18)?.index, 0, "wrapped, not drifted")
        XCTAssertEqual(allThree.highlight(frame: 19)?.index, 0)
        XCTAssertEqual(allThree.highlight(frame: 24)?.index, 1)
        // Far into a long check the cycle must still be in step, not off by an accumulated frame.
        XCTAssertEqual(allThree.highlight(frame: 1_800)?.index, 0)
    }

    func testOneLightPulsesInPlaceForAGranularRescan() {
        let onlyGit = LightAnimator(scanning: [1])
        XCTAssertEqual(onlyGit.cycleLength, 6)
        // Every frame stays on light 1: that is what makes the flourish say *which* check is
        // running rather than merely that something is.
        for frame in 0..<40 {
            XCTAssertEqual(onlyGit.highlight(frame: frame)?.index, 1, "frame \(frame)")
        }
    }

    func testNothingScanningMeansNoHighlight() {
        XCTAssertNil(LightAnimator(scanning: []).highlight(frame: 0))
        XCTAssertNil(LightAnimator(scanning: []).highlight(frame: 7))
        XCTAssertNil(allThree.highlight(frame: -1), "a negative frame must not index the array")
    }

    func testThePulseStartsAtZeroSoStartingAndStoppingIsInvisible() {
        // phase 0 renders identically to the idle icon. If the first frame were mid-pulse, the
        // icon would visibly jump the instant a check began and again when it ended.
        XCTAssertEqual(LightAnimator.pulse(frame: 0), 0)
        XCTAssertEqual(allThree.highlight(frame: 0)?.phase, 0)
        XCTAssertEqual(LightAnimator.pulse(frame: 6), 0, "and at each light's first frame")
        XCTAssertEqual(LightAnimator.pulse(frame: 12), 0)
    }

    func testThePulseIsATriangleWithinZeroToOne() {
        let phases = (0..<6).map { LightAnimator.pulse(frame: $0) }
        XCTAssertEqual(phases[0], 0)
        XCTAssertEqual(phases[3], 1, "peaks mid-hold")
        // Rises then falls. A sawtooth would snap from full to nothing every sixth frame, which
        // on a single pulsing light reads as a glitch rather than a heartbeat.
        XCTAssertTrue(phases[0] < phases[1] && phases[1] < phases[2] && phases[2] < phases[3])
        XCTAssertTrue(phases[3] > phases[4] && phases[4] > phases[5])
        for (frame, phase) in phases.enumerated() {
            XCTAssertTrue((0...1).contains(phase), "frame \(frame) phase \(phase) out of range")
        }
    }
}

/// Icon geometry, in both sizes and both orientations. Every stack of three squares and two gaps
/// comes to exactly its art length, so there is no slack outside square 0, which is why the
/// checking ring is drawn inside each square's footprint. These tests keep that true if a side
/// ever changes, and pin the four layouts decision *A larger icon keeps three squares in the
/// 22pt bar, touching when stacked* records.
final class IndicatorGeometryTests: XCTestCase {
    private static let layouts: [(IconOrientation, IconSize)] = IconSize.allCases.flatMap { size in
        IconOrientation.allCases.map { ($0, size) }
    }

    func testNothingDrawnFallsOutsideTheImage() {
        for (orientation, size) in Self.layouts {
            let bounds = NSRect(
                origin: .zero, size: StatusIndicatorImage.imageSize(orientation: orientation, size: size)
            )
            for index in 0..<3 {
                let square = StatusIndicatorImage.indicatorRect(
                    index: index, orientation: orientation, size: size
                )
                // The checking flash strokes inside this rect, so containing it contains that.
                XCTAssertTrue(bounds.contains(square), "\(size) \(orientation) square \(index) clips")
            }
        }
    }

    func testSquareZeroIsLeftmostHorizontallyAndTopmostVertically() {
        for size in IconSize.allCases {
            let horizontal = (0..<3).map {
                StatusIndicatorImage.indicatorRect(index: $0, orientation: .horizontal, size: size).minX
            }
            XCTAssertEqual(horizontal, horizontal.sorted(), "\(size): index 0 must be leftmost")
            // AppKit's origin is bottom-left, so top-to-bottom means *descending* y.
            let vertical = (0..<3).map {
                StatusIndicatorImage.indicatorRect(index: $0, orientation: .vertical, size: size).minY
            }
            XCTAssertEqual(vertical, vertical.sorted().reversed(), "\(size): index 0 must be the top")
        }
    }

    func testTheThreeSquaresDoNotOverlap() {
        // Touching squares share an edge, which `intersects` does not count as overlap.
        for (orientation, size) in Self.layouts {
            let rects = (0..<3).map {
                StatusIndicatorImage.indicatorRect(index: $0, orientation: orientation, size: size)
            }
            XCTAssertFalse(rects[0].intersects(rects[1]), "\(size) \(orientation)")
            XCTAssertFalse(rects[1].intersects(rects[2]), "\(size) \(orientation)")
        }
    }

    /// The four layouts, by the numbers: side, gap, image size, and where each square starts
    /// along the row or column.
    func testEachSizeAndOrientationDrawsTheDecidedGeometry() {
        struct Expected {
            let side: CGFloat
            let gap: CGFloat
            let image: NSSize
            let leading: [CGFloat]
        }
        let expected: [String: Expected] = [
            "regular horizontal": Expected(
                side: 5, gap: 1.5, image: NSSize(width: 18, height: 9), leading: [0, 6.5, 13]
            ),
            "regular vertical": Expected(
                side: 5, gap: 1.5, image: NSSize(width: 9, height: 18), leading: [0, 6.5, 13]
            ),
            "larger horizontal": Expected(
                side: 7, gap: 1.5, image: NSSize(width: 24, height: 11), leading: [0, 8.5, 17]
            ),
            "larger vertical": Expected(
                side: 6, gap: 0, image: NSSize(width: 10, height: 18), leading: [0, 6, 12]
            ),
        ]
        for (orientation, size) in Self.layouts {
            let name = "\(size) \(orientation)"
            guard let want = expected[name] else { return XCTFail("no expectation for \(name)") }
            let geometry = IndicatorGeometry.of(orientation, size)
            XCTAssertEqual(geometry.squareLength, want.side, name)
            XCTAssertEqual(geometry.squareGap, want.gap, name)
            let image = StatusIndicatorImage.imageSize(orientation: orientation, size: size)
            XCTAssertEqual(image, want.image, name)
            XCTAssertLessThanOrEqual(image.height, 22, "\(name) must fit the 22pt menu bar")
            for index in 0..<3 {
                let square = StatusIndicatorImage.indicatorRect(
                    index: index, orientation: orientation, size: size
                )
                XCTAssertEqual(square.width, want.side, name)
                XCTAssertEqual(square.height, want.side, name)
                // Measured from the leading edge: the left of a row, the top of a column.
                let leading = orientation == .horizontal ? square.minX : image.height - square.maxY
                XCTAssertEqual(leading, want.leading[index], "\(name) square \(index)")
            }
        }
    }

    func testOnlyTheLargerColumnTouchesAndOnlyItSeamsAFailingFill() {
        for (orientation, size) in Self.layouts {
            let geometry = IndicatorGeometry.of(orientation, size)
            let stacked = size == .larger && orientation == .vertical
            XCTAssertEqual(geometry.touching, stacked, "\(size) \(orientation)")
            XCTAssertEqual(geometry.failingSeam > 0, stacked, "\(size) \(orientation)")
        }
    }

    func testTheLargerRowIsWiderAndTheLargerColumnNoTaller() {
        let row = StatusIndicatorImage.imageSize(orientation: .horizontal, size: .larger)
        let column = StatusIndicatorImage.imageSize(orientation: .vertical, size: .larger)
        XCTAssertEqual(row.width, 24, "the status item widens from 18pt to 24pt of art")
        XCTAssertEqual(column.height, 18, "the column keeps the bar's 2pt above and below")
    }
}

/// The larger column's squares touch, so where two meet nothing but their shapes keeps them
/// apart. Two failing squares filled to the edge are one 6 × 12 bar, and a failing square over an
/// unknown one runs into its filled half; either reads as a shape that is no verdict. Measured
/// with color drained (monochrome, alpha only), as *Differentiate without color* draws it.
final class TouchingSquaresTests: XCTestCase {
    private static let scale = 8
    /// How far from the shared edge a lighter row must appear: a passing outline is 1.4pt, so a
    /// hollow inside shows within this, and so does the failing seam.
    private static let reach: CGFloat = 2

    /// Every pair of verdicts, and the setup triangle in the middle, in all 27 + 9 columns: at
    /// each edge where two squares meet, within `reach` of it on one side or the other, a row
    /// across the middle third of the square is less than half inked. That row is a hollow
    /// inside, the clear half of an unknown square, or a failing square's seam: the two differ in
    /// fill or outline right where they touch.
    func testAdjacentTouchingSquaresDifferInFillOrOutlineInEveryVerdictCombination() {
        let states: [LightState] = [.pass, .fail, .unknown]
        var columns: [[IndicatorSlot]] = []
        for top in states {
            for middle in states {
                for bottom in states {
                    columns.append([.light(top), .light(middle), .light(bottom)])
                }
            }
            for bottom in states { columns.append([.light(top), .setup, .light(bottom)]) }
        }
        XCTAssertEqual(columns.count, 36)
        for slots in columns {
            let image = StatusIndicatorImage.make(
                slots: slots, orientation: .vertical, size: .larger, palette: .monochrome
            )
            guard let bitmap = Self.render(image) else { return XCTFail("could not render") }
            for edge in 0..<2 {
                let upper = StatusIndicatorImage.indicatorRect(
                    index: edge, orientation: .vertical, size: .larger
                )
                let lower = StatusIndicatorImage.indicatorRect(
                    index: edge + 1, orientation: .vertical, size: .larger
                )
                XCTAssertEqual(upper.minY, lower.maxY, "the larger column's squares must touch")
                let lightest = Self.lightestRow(in: bitmap, around: upper.minY, square: upper)
                XCTAssertLessThan(
                    lightest, 0.5,
                    "\(Self.describe(slots[edge])) over \(Self.describe(slots[edge + 1])) in "
                        + "\(slots.map(Self.describe)) run together where they touch"
                )
            }
        }
    }

    /// The least-inked pixel row within `reach` of the edge at `y` (points, bottom-left origin),
    /// each row averaged across the middle third of the square, clear of the rounded corners.
    private static func lightestRow(in bitmap: NSBitmapImageRep, around y: CGFloat, square: NSRect) -> Double {
        let height = CGFloat(bitmap.pixelsHigh) / CGFloat(scale)
        let firstColumn = Int((square.minX + square.width / 3) * CGFloat(scale))
        let lastColumn = Int((square.maxX - square.width / 3) * CGFloat(scale))
        let firstRow = Int((height - y - reach) * CGFloat(scale))
        let lastRow = Int((height - y + reach) * CGFloat(scale))
        var lightest = 1.0
        for row in max(0, firstRow)..<min(bitmap.pixelsHigh, lastRow) {
            var total = 0.0
            for column in firstColumn..<lastColumn {
                total += Double(bitmap.colorAt(x: column, y: row)?.alphaComponent ?? 0)
            }
            lightest = min(lightest, total / Double(lastColumn - firstColumn))
        }
        return lightest
    }

    private static func render(_ image: NSImage) -> NSBitmapImageRep? {
        let size = image.size
        guard let bitmap = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: Int(size.width) * scale,
            pixelsHigh: Int(size.height) * scale, bitsPerSample: 8, samplesPerPixel: 4,
            hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0,
            bitsPerPixel: 0
        ) else { return nil }
        bitmap.size = size
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        image.draw(in: NSRect(origin: .zero, size: size))
        NSGraphicsContext.restoreGraphicsState()
        return bitmap
    }

    private static func describe(_ slot: IndicatorSlot) -> String {
        switch slot {
        case .light(let state): return "\(state)"
        case .setup: return "setup"
        case .empty: return "empty"
        }
    }
}

/// Which circles animate for a given set of in-flight checks. Pure, and the mapping is what
/// makes the flourish informative: a granular re-scan of git must pulse the git circle, not
/// light 0, and a full scan that is down to its last light must pulse only that one.
final class ScanScopeTests: XCTestCase {
    @MainActor
    func testAFullRunSweepsEveryCircle() {
        XCTAssertEqual(AppDelegate.scanIndices(forKeys: Set(StatusStore.lightOrder)), [0, 1, 2])
    }

    @MainActor
    func testAGranularRescanPulsesThatLightsOwnCircle() {
        for (index, key) in StatusStore.lightOrder.enumerated() {
            XCTAssertEqual(AppDelegate.scanIndices(forKeys: [key]), [index], key)
        }
    }

    @MainActor
    func testAnUnknownKeyFallsBackToSweepingEverything() {
        // Better to over-animate than to animate the wrong circle: an unrecognized key means
        // the daemon and the app disagree about light names, and claiming "git is running" then
        // would be a lie about which check is touching the disk.
        XCTAssertEqual(AppDelegate.scanIndices(forKeys: ["nonexistent"]), [0, 1, 2])
        XCTAssertEqual(AppDelegate.scanIndices(forKeys: ["git", "nonexistent"]), [0, 1, 2])
    }

    @MainActor
    func testNothingInFlightAnimatesNothing() {
        // The empty set is how the animation learns to stop, so it must not fall through to the
        // unknown-key case and sweep all three over checks that have all finished.
        XCTAssertEqual(AppDelegate.scanIndices(forKeys: []), [])
    }

    @MainActor
    func testTheSurvivingCirclesStayInPaintOrder() {
        // A Set has no order of its own. Reading the sweep off the keys instead of off
        // lightOrder would animate right-to-left or middle-out depending on hashing, which is
        // the kind of bug that reproduces on one machine and not the next.
        XCTAssertEqual(AppDelegate.scanIndices(forKeys: ["thirdparty", "apple"]), [0, 2])
        XCTAssertEqual(AppDelegate.scanIndices(forKeys: ["apple", "thirdparty"]), [0, 2])
        XCTAssertEqual(AppDelegate.scanIndices(forKeys: ["thirdparty", "git"]), [1, 2])
    }
}

/// The verdict must survive the loss of color, because for red-green color vision deficiency
/// — the most common kind — a red dot beside a green dot conveys nothing.
final class ColorIndependenceTests: XCTestCase {
    func testEveryStateHasADistinctShapeTreatment() {
        // Shape is the carrier: filled for fail, hollow for pass, split on the diagonal for
        // unknown. With color drained all three share one ink, so only the drawn pixels differ.
        let mono = IndicatorPalette.monochrome
        let inks = [LightState.pass, .fail, .unknown].map { StatusIndicatorImage.color(for: $0, palette: mono) }
        XCTAssertEqual(Set(inks).count, 1, "with color drained, every state shares one ink by design")
        // Each pair of states must differ in at least a quarter of the pixels that separate
        // passing from failing, measured as the summed alpha difference of one square drawn alone.
        let alphas = [LightState.pass, .unknown, .fail].map { Self.alphas(of: $0, palette: mono) }
        let apart = Self.distance(alphas[0], alphas[2])
        XCTAssertGreaterThan(Self.distance(alphas[0], alphas[1]), apart / 4, "unknown reads as passing")
        XCTAssertGreaterThan(Self.distance(alphas[1], alphas[2]), apart / 4, "unknown reads as failing")
    }

    func testUnknownIsInkedOnItsUpperLeftHalfOnly() {
        // The split is the shape: inside the outline, the upper-left corner is inked and the
        // lower-right corner is not. Pixel rows run top to bottom, at 8 pixels per point.
        let alphas = Self.alphas(of: .unknown, palette: .monochrome)
        let size = StatusIndicatorImage.imageSize(orientation: .horizontal)
        let square = StatusIndicatorImage.indicatorRect(index: 0, orientation: .horizontal)
        let height = Int(size.height) * 8
        func alpha(_ point: NSPoint) -> Double {
            let column = Int(point.x * 8)
            let row = Int((size.height - point.y) * 8)
            return alphas[column * height + row]
        }
        let upperLeft = alpha(NSPoint(x: square.minX + 1.4, y: square.maxY - 1.4))
        let lowerRight = alpha(NSPoint(x: square.maxX - 1.4, y: square.minY + 1.4))
        XCTAssertGreaterThan(upperLeft, 0.5, "the upper-left half is not filled")
        XCTAssertLessThan(lowerRight, 0.2, "the lower-right half is not empty")
    }

    private static func distance(_ left: [Double], _ right: [Double]) -> Double {
        // zip pairs each pixel's alpha in one render with the same pixel in the other.
        zip(left, right).reduce(0) { $0 + abs($1.0 - $1.1) }
    }

    private static func alphas(of state: LightState, palette: IndicatorPalette) -> [Double] {
        let image = StatusIndicatorImage.make(states: [state], orientation: .horizontal, palette: palette)
        let scale = 8
        let size = image.size
        guard let bitmap = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: Int(size.width) * scale, pixelsHigh: Int(size.height) * scale,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
        ) else { return [] }
        bitmap.size = size
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        image.draw(in: NSRect(origin: .zero, size: size))
        NSGraphicsContext.restoreGraphicsState()
        var values: [Double] = []
        for column in 0..<bitmap.pixelsWide {
            for row in 0..<bitmap.pixelsHigh {
                values.append(Double(bitmap.colorAt(x: column, y: row)?.alphaComponent ?? 0))
            }
        }
        return values
    }

    func testUnknownIsNeverAPalettesFailingHue() {
        // A broken light must not borrow the hue that means "act on this".
        for palette in [IndicatorPalette.accessible, .traffic] {
            XCTAssertNotEqual(
                StatusIndicatorImage.color(for: .unknown, palette: palette),
                StatusIndicatorImage.color(for: .fail, palette: palette), "\(palette)"
            )
        }
    }

    func testTheDefaultPaletteAvoidsTheRedGreenPairing() {
        let pass = StatusIndicatorImage.color(for: .pass, palette: .accessible)
        let fail = StatusIndicatorImage.color(for: .fail, palette: .accessible)
        XCTAssertEqual(fail, NSColor.systemOrange)
        XCTAssertNotEqual(pass, NSColor.systemGreen, "green/red is what the default avoids")
        XCTAssertNotEqual(fail, NSColor.systemRed)
    }

    func testPassingUsesMenubarInkRatherThanAHueThatCanMatchTheDesktop() {
        // The menubar is translucent and tints from the desktop behind it, so any hue can end up
        // sitting on itself. labelColor is the one the system guarantees will contrast.
        XCTAssertEqual(StatusIndicatorImage.color(for: .pass, palette: .accessible), .labelColor)
        for hue in [NSColor.systemBlue, .systemTeal, .systemIndigo] {
            XCTAssertNotEqual(
                StatusIndicatorImage.color(for: .pass, palette: .accessible), hue,
                "a passing square must not depend on a hue the menubar can match"
            )
        }
    }

    func testTrafficRemainsAvailableForThoseWhoPreferIt() {
        XCTAssertEqual(StatusIndicatorImage.color(for: .pass, palette: .traffic), .systemGreen)
        XCTAssertEqual(StatusIndicatorImage.color(for: .fail, palette: .traffic), .systemRed)
        XCTAssertEqual(IndicatorPalette(rawValue: "traffic"), .traffic)
    }

    func testDifferentiateWithoutColorForcesMonochromeWhateverIsRequested() {
        // The system setting overrides the preference rather than merging with it: somebody who
        // asked the OS for shapes-not-color has already answered this question globally.
        for requested in IndicatorPalette.allCases {
            let resolved = StatusIndicatorImage.effectivePalette(requested)
            if StatusIndicatorImage.differentiateWithoutColor {
                XCTAssertEqual(resolved, .monochrome, "\(requested) must collapse to monochrome")
            } else {
                XCTAssertEqual(resolved, requested)
            }
        }
    }

    func testEveryStateStillRendersInsideTheImageBounds() {
        for orientation in IconOrientation.allCases {
            let bounds = NSRect(origin: .zero, size: StatusIndicatorImage.imageSize(orientation: orientation))
            for index in 0..<3 {
                let square = StatusIndicatorImage.indicatorRect(index: index, orientation: orientation)
                XCTAssertTrue(bounds.contains(square), "square \(index) escapes \(orientation)")
            }
        }
    }

    func testTheAccessibilityDescriptionNamesTheVerdictsRatherThanColors() {
        let image = StatusIndicatorImage.make(states: [.pass, .fail, .unknown], orientation: .horizontal)
        let description = image.accessibilityDescription ?? ""
        XCTAssertEqual(description, "Downtimer: pass, fail, unknown")
        for colorWord in ["red", "green", "blue", "orange", "amber"] {
            XCTAssertFalse(description.lowercased().contains(colorWord), "names a color: \(colorWord)")
        }
    }
}

/// The menu rows have to speak the same language as the icon, or the two disagree about what a
/// verdict looks like — and the menu is the surface a screen reader and a keyboard user reach.
final class MenuMarkerTests: XCTestCase {
    func testEveryStateHasItsOwnGlyph() {
        let markers = [LightState.pass, .fail, .unknown].map(StatusIndicatorImage.marker(for:))
        XCTAssertEqual(Set(markers).count, 3, "two states sharing a glyph is two states unlabeled")
    }

    func testTheGlyphsMirrorTheIconsFilledAndHollowLanguage() {
        // Hollow for nothing-to-do, filled for wants-attention, split on the diagonal for no
        // verdict — the same three treatments the drawn squares use.
        XCTAssertEqual(StatusIndicatorImage.marker(for: .pass), "\u{25A1}")
        XCTAssertEqual(StatusIndicatorImage.marker(for: .fail), "\u{25A0}")
        XCTAssertEqual(StatusIndicatorImage.marker(for: .unknown), "\u{25E9}")
    }

    func testNoMarkerIsAnEmoji() {
        // An emoji ignores the palette preference and Differentiate Without Color, renders at a
        // size and hue the font vendor picked, and conveys its meaning only in that hue.
        for state in [LightState.pass, .fail, .unknown] {
            for scalar in StatusIndicatorImage.marker(for: state).unicodeScalars {
                XCTAssertFalse(scalar.properties.isEmoji, "\(state) uses an emoji marker")
            }
        }
    }

    func testTheTintIsAppliedToTheGlyphAloneAndNotTheLabel() {
        let row = Typography.menuVerdict(marker: "\u{25A0}", text: "Git repos", tint: .systemOrange)
        var markerRange = NSRange()
        let markerColor = row.attribute(.foregroundColor, at: 0, effectiveRange: &markerRange)
        XCTAssertEqual(markerColor as? NSColor, .systemOrange)
        XCTAssertEqual(markerRange.length, 1, "only the glyph is tinted")
        let labelColor = row.attribute(.foregroundColor, at: row.length - 1, effectiveRange: nil)
        XCTAssertEqual(labelColor as? NSColor, .labelColor, "the label keeps the menu's own ink")
    }

    func testTheRowStillReadsAsWordsForAScreenReader() {
        let row = Typography.menuVerdict(marker: "\u{25A1}", text: "Apple", tint: .systemBlue)
        XCTAssertTrue(row.string.hasSuffix("Apple"), "the name must survive the glyph prefix")
    }
}
