import Foundation

/// Drives the scanning flourish on the menubar icon: frame number in, which square is lit and
/// how far through its pulse it is out.
///
/// Deliberately free of `Timer`, `NSImage` and `AppDelegate`. The parts worth getting right are
/// the cycle order, the wrap back to the first light and the single-light case that a granular
/// re-scan produces, and all three are arithmetic — so they are testable without a menubar.
struct LightAnimator {
    /// Which square is lit this frame, and how far through its pulse it is, 0...1.
    struct Highlight: Equatable {
        let index: Int
        /// 0 renders identically to the idle icon, which is what makes starting and stopping
        /// the animation invisible rather than a snap.
        let phase: Double
    }

    /// Circle indices being scanned, in paint order. A full run contains all three; a re-scan of
    /// one light contains one, so the flourish also says *which* light is being re-checked.
    let scanning: [Int]

    /// Six frames at 15fps is 0.4s per light, so a left-to-right sweep of three takes 1.2s —
    /// slow enough to read as travel rather than a flicker, fast enough to feel responsive.
    static let framesPerLight = 6
    static let frameInterval: TimeInterval = 1.0 / 15.0

    func highlight(frame: Int) -> Highlight? {
        guard !scanning.isEmpty, frame >= 0 else { return nil }
        let index = scanning[(frame / Self.framesPerLight) % scanning.count]
        return Highlight(index: index, phase: Self.pulse(frame: frame))
    }

    /// Triangle, not a sawtooth: the ring grows then shrinks back to nothing. A saw would snap
    /// from full to zero every sixth frame, which on a single pulsing light reads as a glitch.
    static func pulse(frame: Int) -> Double {
        let within = frame % framesPerLight
        let half = Double(framesPerLight) / 2
        let rising = Double(within) < half
        let phase = rising
            ? Double(within) / half
            : Double(framesPerLight - within) / half
        return min(max(phase, 0), 1)
    }

    /// Whole frames in one full cycle, so a test can assert the sweep repeats rather than drifts.
    var cycleLength: Int { scanning.count * Self.framesPerLight }
}

/// What a re-scan menu row stores. A struct rather than the bare key string so the row can
/// name the light in the alert and the tooltip without re-reading status.json to find its label.
struct ScanRequest {
    let key: String
    let label: String
    /// The status menu's one-time *Check anyway*: the run is started with `--check-anyway`, so the
    /// checks a low data connection skips run once, and nothing is stored for the next run.
    var checkAnyway = false
}
