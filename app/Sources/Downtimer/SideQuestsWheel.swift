import AppKit
import SwiftUI

/// The Side Quests wheel: a reel of things, a pointer that ticks past each entry, each entry's
/// own color beside its label, and a muted lightbulb trim. What it draws is decided by
/// `SideQuestsModel` (where the reel is) and `WheelFeedback` (sound and contrast); the view only
/// draws the numbers it is given.
struct WheelView: View {
    @ObservedObject var model: SideQuestsModel
    @ObservedObject var feedback: WheelFeedback

    var body: some View {
        let decor = WheelDecor(increaseContrast: feedback.increaseContrast)
        VStack(spacing: 10) {
            // Redrawn every frame only while a spin runs; at rest the timeline is paused.
            TimelineView(.animation(minimumInterval: 1.0 / 60, paused: !model.isSpinning)) {
                context in
                let position = model.position(at: context.date)
                reel(at: position)
                    .overlay(alignment: .trailing) { pointer(at: position) }
                    .overlay { if decor.showsTrim { trim(at: position) } }
            }
            .frame(height: SideQuestsView.rowHeight * CGFloat(2 * SideQuestsView.rowsAround + 1))
            .clipped()
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .strokeBorder(Color.accentColor, lineWidth: decor.bandLineWidth)
                    .frame(height: SideQuestsView.rowHeight)
            )
            .background(RoundedRectangle(cornerRadius: 8).fill(Color(NSColor.controlBackgroundColor)))
            .overlay { if decor.showsTexture { sheen } }
            // A click on a turning wheel skips to where it was going.
            .onTapGesture { model.skip() }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(localized("Side quests wheel"))
            .accessibilityValue(model.landedThing?.name ?? (model.isSpinning ? "spinning" : "at rest"))
            HStack {
                if model.isSpinning {
                    Button(localized("Skip")) { model.skip() }
                        .keyboardShortcut(.cancelAction)
                } else {
                    Button(model.landed == nil ? localized("Spin") : localized("Spin Again")) {
                        model.spinWheel()
                    }
                        .keyboardShortcut(.defaultAction)
                        .disabled(model.slots.isEmpty)
                }
            }
        }
        // The click follows the spin the model starts and stops, never the frames drawn. Keyed
        // by the start time, because a respin can repeat the last spin's motion exactly.
        .onChange(of: model.spin?.started) { _ in feedback.spinChanged(model.spin?.motion) }
    }

    /// The rows around `position`: the one nearest it in the middle, its neighbors above and
    /// below, offset by the fraction so the reel moves smoothly between whole rows.
    private func reel(at position: Double) -> some View {
        let count = model.slots.count
        let nearest = position.rounded()
        let fraction = position - nearest
        return ZStack {
            if count > 0 {
                ForEach(-(SideQuestsView.rowsAround + 1)...(SideQuestsView.rowsAround + 1),
                        id: \.self) { step in
                    let index = WheelSpin.slot(at: nearest + Double(step), count: count)
                    reelRow(model.slots[index].thing, color: WheelPalette.color(for: index),
                            centered: step == 0 && !model.isSpinning)
                        .frame(height: SideQuestsView.rowHeight)
                        .offset(y: (CGFloat(step) - CGFloat(fraction)) * SideQuestsView.rowHeight)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    /// One entry: its color as a bar and a light tint, never the only cue, beside its label.
    private func reelRow(_ thing: SideQuestThing, color: Color, centered: Bool) -> some View {
        HStack(spacing: 8) {
            RoundedRectangle(cornerRadius: 2).fill(color).frame(width: 6)
                .padding(.vertical, 6)
            VStack(spacing: 1) {
                Text(thing.name).font(Font(Typography.body))
                    .fontWeight(centered ? .semibold : .regular)
                    .lineLimit(1).truncationMode(.middle)
                Text(SideQuestsView.summary(thing)).font(Font(Typography.secondary))
                    .foregroundColor(.secondary)
                    .lineLimit(1).truncationMode(.tail)
            }
            .frame(maxWidth: .infinity)
        }
        .padding(.leading, 10).padding(.trailing, 22)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(color.opacity(0.12))
    }

    /// The pointer at the band's trailing edge, pushed by each passing entry and springing back.
    private func pointer(at position: Double) -> some View {
        Image(systemName: "arrowtriangle.left.fill")
            .font(.system(size: 14))
            .foregroundColor(.primary)
            .rotationEffect(.degrees(-WheelSpin.pointerDeflection(at: position) * 30),
                            anchor: .trailing)
            .padding(.trailing, 4)
            .accessibilityHidden(true)
    }

    /// The lightbulb trim along the top and bottom edges: muted, and alternating while it spins.
    private func trim(at position: Double) -> some View {
        let phase = model.isSpinning ? Int(position.rounded(.down)) : 0
        let row = HStack(spacing: 0) {
            ForEach(0..<WheelDecor.bulbsPerEdge, id: \.self) { bulb in
                Circle()
                    .fill(Color.yellow.opacity(WheelDecor.bulbLit(bulb, phase: phase) ? 0.55 : 0.2))
                    .frame(width: 5, height: 5)
                    .frame(maxWidth: .infinity)
            }
        }
        return VStack {
            row
            Spacer(minLength: 0)
            row
        }
        .padding(.vertical, 3)
        .accessibilityHidden(true)
    }

    /// The texture: a soft sheen over the reel, as light catches a painted wheel.
    private var sheen: some View {
        RoundedRectangle(cornerRadius: 8)
            .fill(LinearGradient(colors: [Color.white.opacity(0.10), .clear, Color.black.opacity(0.06)],
                                 startPoint: .top, endPoint: .bottom))
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }
}

/// What the wheel draws besides its entries. Under *Increase contrast* the trim and the texture go
/// and each entry keeps its color and its label, with the band drawn heavier.
struct WheelDecor: Equatable {
    let increaseContrast: Bool

    static let bulbsPerEdge = 14

    var showsTrim: Bool { !increaseContrast }
    var showsTexture: Bool { !increaseContrast }
    var bandLineWidth: CGFloat { increaseContrast ? 3 : 2 }

    /// Every other bulb lit, the pattern moving one bulb per entry the reel passes.
    static func bulbLit(_ bulb: Int, phase: Int) -> Bool { (bulb + phase) % 2 == 0 }
}

/// Each entry's color, by its place on the wheel. System colors, which adapt to light, dark and
/// *Increase contrast* themselves; none of the hues the menubar's palettes give a light's state,
/// so an entry never reads as failing or passing. Its label is always beside it.
enum WheelPalette {
    static let colors: [Color] = [.blue, .purple, .teal, .pink, .indigo, .brown, .cyan, .mint]

    static func color(for index: Int) -> Color {
        colors[((index % colors.count) + colors.count) % colors.count]
    }
}

extension WheelSpin {
    /// When the pointer passes each entry, in seconds from the start: one tick per row boundary
    /// the reel crosses, found by inverting the cubic ease-out `position(after:)` draws.
    func tickTimes() -> [TimeInterval] {
        let travel = to - from
        guard duration > 0, travel >= 1 else { return [] }
        // A map of each boundary between two rows to the moment the reel's middle crosses it.
        return (0..<Int(travel.rounded(.down))).map { crossed in
            let eased = (Double(crossed) + 0.5) / travel
            return (1 - cbrt(1 - eased)) * duration
        }
    }

    /// How far the pointer is pushed at `position`, 0 to 1: most as an entry's edge passes under
    /// it, nothing in the middle of an entry, so at rest it points straight.
    static func pointerDeflection(at position: Double) -> Double {
        let within = position - position.rounded(.down)
        return max(0, 1 - abs(within - 0.5) / 0.25)
    }
}

/// The wheel's sound and contrast, read from the system the supported way and injected for tests.
@MainActor
final class WheelFeedback: NSObject, ObservableObject {
    struct Environment {
        /// The value of the global `com.apple.sound.uiaudio.enabled`, which System Settings →
        /// Sound → *Play user interface sound effects* writes. Read through CFPreferences at each
        /// spin, as the model reads Reduce Motion.
        var soundEffectsSetting: () -> Any? = {
            CFPreferencesCopyAppValue(
                "com.apple.sound.uiaudio.enabled" as CFString, kCFPreferencesAnyApplication
            )
        }
        var increaseContrast: () -> Bool = {
            NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast
        }
        /// Where *Increase contrast* changes are posted: NSWorkspace's own center.
        var notificationCenter: NotificationCenter = NSWorkspace.shared.notificationCenter
        var playTick: @MainActor () -> Void = { WheelFeedback.playSystemTick() }
        var after: (TimeInterval, @escaping @MainActor () -> Void) -> Void = { delay, work in
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) {
                Task { @MainActor in work() }
            }
        }
    }

    private let environment: Environment
    @Published private(set) var increaseContrast: Bool
    private var tickToken = 0

    init(environment: Environment = Environment()) {
        self.environment = environment
        increaseContrast = environment.increaseContrast()
        super.init()
        environment.notificationCenter.addObserver(
            self, selector: #selector(displayOptionsChanged(_:)),
            name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil
        )
    }

    @objc private func displayOptionsChanged(_ notification: Notification) {
        increaseContrast = environment.increaseContrast()
    }

    /// Whether the setting says to play interface sounds. Absent means the system default, which is
    /// on: a Mac where nobody touched the setting stores no value. A stored number is the answer,
    /// and any other stored value could not be read, so the wheel stays silent.
    nonisolated static func soundEffectsOn(_ value: Any?) -> Bool {
        guard let value else { return true }
        return (value as? NSNumber)?.boolValue ?? false
    }

    /// A spin started (`motion`) or ended (nil). Each start schedules one click per entry the
    /// pointer will pass, only while the setting reads on; an end or a new spin cancels the rest.
    func spinChanged(_ motion: WheelSpin?) {
        tickToken += 1
        guard let motion, Self.soundEffectsOn(environment.soundEffectsSetting()) else { return }
        let token = tickToken
        for time in motion.tickTimes() {
            environment.after(time) { [weak self] in
                guard let self, self.tickToken == token else { return }
                self.environment.playTick()
            }
        }
    }

    private static let tick: NSSound? = {
        let sound = NSSound(named: "Tink")
        sound?.volume = 0.25
        return sound
    }()

    /// One short system click. A click still sounding is not restarted, so a fast reel never
    /// stacks them into a buzz.
    static func playSystemTick() {
        guard let tick, !tick.isPlaying else { return }
        tick.play()
    }
}
