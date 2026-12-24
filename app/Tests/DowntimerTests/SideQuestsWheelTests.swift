import AppKit
import XCTest
@testable import Downtimer

/// The wheel's pointer ticks, its click and its *Increase contrast* drawing, from injected system
/// answers: no test here reads the Mac's sound or display settings, or plays a sound.
@MainActor
final class SideQuestsWheelTests: XCTestCase {
    private var pending: [@MainActor () -> Void] = []
    private var ticks = 0

    private func feedback(
        sound: Any?, contrast: @escaping () -> Bool = { false },
        center: NotificationCenter = NotificationCenter()
    ) -> WheelFeedback {
        var environment = WheelFeedback.Environment()
        environment.soundEffectsSetting = { sound }
        environment.increaseContrast = contrast
        environment.notificationCenter = center
        environment.playTick = { [weak self] in self?.ticks += 1 }
        environment.after = { [weak self] _, work in self?.pending.append(work) }
        return WheelFeedback(environment: environment)
    }

    private func runPending() {
        let work = pending
        pending = []
        work.forEach { $0() }
    }

    func testThePointerTicksOncePerEntryItPasses() {
        let spin = WheelSpin(from: 3, to: 3 + 14, duration: WheelSpin.standardDuration)
        let times = spin.tickTimes()
        XCTAssertEqual(times.count, 14)
        XCTAssertEqual(times, times.sorted(), "in the order the reel passes them")
        // At each tick the reel's middle is exactly on a boundary between two rows.
        for (crossed, time) in times.enumerated() {
            XCTAssertLessThan(time, spin.duration)
            XCTAssertEqual(spin.position(after: time), 3.5 + Double(crossed), accuracy: 1e-9)
        }
        XCTAssertEqual(WheelSpin(from: 0, to: 9, duration: 0).tickTimes(), [], "no motion, no tick")
    }

    func testThePointerIsPushedAtAnEdgeAndStraightMidEntry() {
        XCTAssertEqual(WheelSpin.pointerDeflection(at: 4), 0, "at rest it points straight")
        XCTAssertEqual(WheelSpin.pointerDeflection(at: 4.5), 1, accuracy: 1e-9)
        XCTAssertEqual(WheelSpin.pointerDeflection(at: 4.2), 0, accuracy: 1e-9)
        XCTAssertGreaterThan(WheelSpin.pointerDeflection(at: 4.6), 0)
    }

    func testTheSettingClicksOnlyWhenItReadsOn() {
        XCTAssertTrue(WheelFeedback.soundEffectsOn(NSNumber(value: 1)))
        XCTAssertFalse(WheelFeedback.soundEffectsOn(NSNumber(value: 0)))
        // Absent, or a value of another type, could not be read: silent.
        XCTAssertTrue(WheelFeedback.soundEffectsOn(nil), "absent is the system default, on")
        XCTAssertFalse(WheelFeedback.soundEffectsOn("1"))
    }

    func testASpinClicksPerEntryWithSoundOnAndNeverWithoutIt() {
        let spin = WheelSpin(from: 0, to: 12, duration: 1.4)
        let loud = feedback(sound: NSNumber(value: 1))
        loud.spinChanged(spin)
        runPending()
        XCTAssertEqual(ticks, 12)
        ticks = 0
        for setting in [NSNumber(value: 0), nil] as [Any?] {
            feedback(sound: setting).spinChanged(spin)
            runPending()
            XCTAssertEqual(ticks, 0, "\(String(describing: setting))")
        }
    }

    func testASkippedSpinStopsClicking() {
        let loud = feedback(sound: NSNumber(value: 1))
        loud.spinChanged(WheelSpin(from: 0, to: 12, duration: 1.4))
        loud.spinChanged(nil)
        runPending()
        XCTAssertEqual(ticks, 0, "the clicks scheduled for the skipped spin do not play")
    }

    func testIncreaseContrastDropsTheTrimAndTextureAndFollowsTheSetting() {
        let center = NotificationCenter()
        var increased = false
        let watched = feedback(sound: nil, contrast: { increased }, center: center)
        XCTAssertFalse(watched.increaseContrast)
        increased = true
        center.post(name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil)
        XCTAssertTrue(watched.increaseContrast, "read again when the system says it changed")

        let plain = WheelDecor(increaseContrast: false)
        XCTAssertTrue(plain.showsTrim)
        XCTAssertTrue(plain.showsTexture)
        let contrasted = WheelDecor(increaseContrast: true)
        XCTAssertFalse(contrasted.showsTrim)
        XCTAssertFalse(contrasted.showsTexture)
        XCTAssertGreaterThan(contrasted.bandLineWidth, plain.bandLineWidth)
    }

    func testEveryEntryKeepsAColorThatCyclesThroughThePalette() {
        let count = WheelPalette.colors.count
        XCTAssertEqual(Set(WheelPalette.colors.map { "\($0)" }).count, count, "no hue repeats")
        XCTAssertEqual(WheelPalette.color(for: count + 2), WheelPalette.color(for: 2))
        XCTAssertEqual(WheelPalette.color(for: -1), WheelPalette.color(for: count - 1))
    }
}
