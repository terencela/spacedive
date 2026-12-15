// Spacedive's one visual system: colours, type, radii, motion and the small controls every surface shares
// (menu-bar panel, onboarding, notch pill, companion labels, countdown pill, Settings).
// Quiet paper and ink; deep blue #2F6BFF deepening into violet is the only colour that speaks. Sentence case,
// the system sans everywhere (tabular digits for clocks, never a monospace face), no status-dot chrome.
import AppKit
import SwiftUI

enum SD {
    /// Appearances that take the night variant of a token.
    private static let nightAppearances: Set<NSAppearance.Name> = [
        .darkAqua, .vibrantDark, .accessibilityHighContrastDarkAqua, .accessibilityHighContrastVibrantDark,
    ]

    /// One token, two hex values: day (aqua) and night (dark aqua), each with its own opacity.
    static func dynamic(_ day: UInt32, _ night: UInt32, la dayAlpha: CGFloat = 1, da nightAlpha: CGFloat = 1) -> Color {
        let dayColor = NSColor(companionHex: day).withAlphaComponent(dayAlpha)
        let nightColor = NSColor(companionHex: night).withAlphaComponent(nightAlpha)
        return Color(nsColor: NSColor(name: nil) { appearance in
            nightAppearances.contains(appearance.name) ? nightColor : dayColor
        })
    }

    // MARK: Colour

    /// Space blue, the one accent. Hi/deep for gradients; deep leans into violet.
    static let blue = dynamic(0x2F6BFF, 0x4A7DFF)
    static let blueHi = dynamic(0x5C8DFF, 0x7AA0FF)
    static let blueDeep = dynamic(0x4A3FE0, 0x5B4FF0)
    static let violet = dynamic(0x6B5CFF, 0x8476FF)
    static let sky = dynamic(0x8FB4FF, 0xA9C4FF)
    /// Tinted fill behind a blue glyph (done steps, the selected choice).
    static let blueSoft = dynamic(0x2F6BFF, 0x4A7DFF, la: 0.10, da: 0.18)
    /// Waiting / paused: the blue muted toward slate; amber only as a tiny accent (pause bars, the countdown).
    static let muted = dynamic(0x7C8AB0, 0x8E9BC0)
    static let mutedDeep = dynamic(0x5E6A8F, 0x6F7BA0)
    static let amber = dynamic(0xC98A1B, 0xE6B45A)
    static let red = dynamic(0xD8484D, 0xF06B6E)
    static let redDeep = dynamic(0xC94448, 0xDB5A5D)
    static let green = dynamic(0x1E9E6A, 0x3AC48C)

    /// Ink: text in three strengths.
    static let ink = dynamic(0x14161C, 0xF1F2F6)
    static let ink2 = dynamic(0x5B616E, 0xA6ABB7)
    static let ink3 = dynamic(0x8E93A0, 0x6E7482)
    /// Paper: the window, the raised card, the sunken well.
    static let paper = dynamic(0xFFFFFF, 0x1A1C23)
    static let paperSunken = dynamic(0xF4F5F8, 0x121419)
    static let paperRaised = dynamic(0xFFFFFF, 0x23262E)
    static let hairline = dynamic(0x14161C, 0xFFFFFF, la: 0.09, da: 0.08)
    static let hairlineStrong = dynamic(0x14161C, 0xFFFFFF, la: 0.15, da: 0.15)
    static let materialTint = dynamic(0xFFFFFF, 0x1C1E26, la: 0.74, da: 0.80)

    /// Primary button and selected-state fill: blue into a touch of violet.
    static let accentGradient = LinearGradient(colors: [blueHi, blue, blueDeep], startPoint: .top, endPoint: .bottom)
    /// The descent trail: the part of a line already travelled (onboarding rail, flight log).
    static let trail = LinearGradient(colors: [blue, violet], startPoint: .top, endPoint: .bottom)

    /// The onboarding descent (fixed, not light/dark: the window is always night sky). Navy high up, ink near the
    /// ground; the rail is a hairline, the marker the one blue→violet thing on it; the horizon glows only at "Ready".
    enum Descent {
        static let navy = Color(nsColor: NSColor(companionHex: 0x0D1534))
        static let night = Color(nsColor: NSColor(companionHex: 0x090D22))
        static let ink = Color(nsColor: NSColor(companionHex: 0x05060C))
        static var sky: LinearGradient { LinearGradient(colors: [navy, night, ink], startPoint: .top, endPoint: .bottom) }
        static let rail = Color.white.opacity(0.10)
        static let tick = Color.white.opacity(0.22)
        static let tickPassed = Color.white.opacity(0.55)
        static let markerHi = Color(nsColor: NSColor(companionHex: 0x6C97FF))
        static let markerLow = Color(nsColor: NSColor(companionHex: 0x7B5CFF))
        static var marker: LinearGradient { LinearGradient(colors: [markerHi, markerLow], startPoint: .top, endPoint: .bottom) }
        /// The part of the rail already descended: fades in from nothing at the top, violet where the marker is.
        static var trail: LinearGradient {
            LinearGradient(colors: [markerHi.opacity(0), markerHi.opacity(0.55), markerLow.opacity(0.85)], startPoint: .top, endPoint: .bottom)
        }
        static let horizon = Color(nsColor: NSColor(companionHex: 0x7B5CFF))
        static let horizonBlue = Color(nsColor: NSColor(companionHex: 0x3D6BFF))
        static let planet = Color(nsColor: NSColor(companionHex: 0x060818))
        /// Grouped rows on the night background: a breath of white, a hairline edge.
        static let surface = Color.white.opacity(0.045)
        static let surfaceLine = Color.white.opacity(0.09)
        static let surfaceOn = Color(nsColor: NSColor(companionHex: 0x6C97FF)).opacity(0.10)
    }

    // MARK: Type (system sans; sizes on a 1.125 step)

    enum Font {
        static let display = SwiftUI.Font.system(size: 24, weight: .semibold)
        /// Onboarding page titles (tracked tighter as they grow).
        static let hero = SwiftUI.Font.system(size: 27, weight: .semibold)
        /// Altitudes on the onboarding rail: tabular digits in the system face.
        static let altitude = SwiftUI.Font.system(size: 11).monospacedDigit()
        static let title = SwiftUI.Font.system(size: 15, weight: .semibold)
        static let headline = SwiftUI.Font.system(size: 13, weight: .semibold)
        static let body = SwiftUI.Font.system(size: 13)
        static let callout = SwiftUI.Font.system(size: 12)
        static let label = SwiftUI.Font.system(size: 12, weight: .semibold)
        static let caption = SwiftUI.Font.system(size: 11, weight: .medium)
        /// Clocks and durations: tabular digits in the system face.
        static let digits = SwiftUI.Font.system(size: 11.5).monospacedDigit()
        static let digitsStrong = SwiftUI.Font.system(size: 11.5, weight: .semibold).monospacedDigit()
        static let pill = SwiftUI.Font.system(size: 14, weight: .medium)
    }

    // MARK: Shape

    enum Radius {
        static let window: CGFloat = 14, panel: CGFloat = 14, card: CGFloat = 10, field: CGFloat = 9
        static let button: CGFloat = 8, segment: CGFloat = 7, keycap: CGFloat = 6
    }

    // MARK: Motion (critically damped by default; a touch of bounce only where something lands)

    enum Motion {
        static var reduce: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
        static func spring(_ response: Double, _ damping: Double) -> Animation {
            reduce ? .easeOut(duration: 0.18) : .spring(response: response, dampingFraction: damping)
        }
        static var snappy: Animation { spring(0.26, 0.9) }
        static var soft: Animation { spring(0.45, 1) }
        static var land: Animation { spring(0.38, 0.8) }
        static let fast = 0.16
    }

    static var reduceTransparency: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency }
    static var increaseContrast: Bool { NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast }
}

// MARK: - Brand mark

/// The arrow as a brand mark (the companion at rest).
struct SparkMark: View {
    var size: CGFloat = 16
    var body: some View {
        SpacediveArrow()
            .fill(LinearGradient(colors: [SD.blueHi, SD.blue, SD.violet], startPoint: .topLeading, endPoint: .bottomTrailing))
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

// MARK: - Controls

/// Press feedback for anything tappable: a slight scale on press, instant on release.
struct SDPress: ButtonStyle {
    var scale: CGFloat = 0.97
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? scale : 1)
            .animation(.easeOut(duration: configuration.isPressed ? 0.08 : 0.16), value: configuration.isPressed)
    }
}

struct SDPrimaryButton: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 14)
            .frame(height: 30)
            .background(RoundedRectangle(cornerRadius: SD.Radius.button, style: .continuous).fill(SD.accentGradient))
            .overlay(RoundedRectangle(cornerRadius: SD.Radius.button, style: .continuous)
                .strokeBorder(.white.opacity(0.18), lineWidth: 0.5))
            .shadow(color: SD.blue.opacity(enabled ? 0.28 : 0), radius: 5, y: 2)
            .opacity(enabled ? 1 : 0.45)
            .scaleEffect(configuration.isPressed ? 0.97 : 1)
            .animation(.easeOut(duration: configuration.isPressed ? 0.08 : 0.16), value: configuration.isPressed)
    }
}

struct SDSecondaryButton: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .medium))
            .foregroundStyle(SD.ink)
            .padding(.horizontal, 12)
            .frame(height: 30)
            .background(RoundedRectangle(cornerRadius: SD.Radius.button, style: .continuous).fill(SD.paperRaised))
            .overlay(RoundedRectangle(cornerRadius: SD.Radius.button, style: .continuous).strokeBorder(SD.hairlineStrong, lineWidth: 0.5))
            .shadow(color: .black.opacity(0.04), radius: 1, y: 0.5)
            .opacity(enabled ? 1 : 0.45)
            .scaleEffect(configuration.isPressed ? 0.97 : 1)
            .animation(.easeOut(duration: configuration.isPressed ? 0.08 : 0.16), value: configuration.isPressed)
    }
}

/// Small bordered button inside a row: run again, stop, open a System Settings pane.
struct SDSmallButton: ButtonStyle {
    var tint: Color = SD.ink
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 11.5, weight: .medium))
            .foregroundStyle(tint)
            .padding(.horizontal, 9)
            .frame(height: 22)
            .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(SD.paperRaised))
            .overlay(RoundedRectangle(cornerRadius: 6, style: .continuous).strokeBorder(SD.hairlineStrong, lineWidth: 0.5))
            .scaleEffect(configuration.isPressed ? 0.96 : 1)
            .animation(.easeOut(duration: configuration.isPressed ? 0.08 : 0.16), value: configuration.isPressed)
    }
}

/// A quiet bordered button on the dark onboarding sky (the secondary choice next to a primary).
struct SDQuietButton: ButtonStyle {
    @Environment(\.isEnabled) private var enabled
    var height: CGFloat = 30
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: height < 28 ? 11.5 : 13, weight: .medium))
            .foregroundStyle(.white.opacity(0.92))
            .padding(.horizontal, height < 28 ? 9 : 13)
            .frame(height: height)
            .background(RoundedRectangle(cornerRadius: height < 28 ? 6 : SD.Radius.button, style: .continuous)
                .fill(.white.opacity(configuration.isPressed ? 0.13 : 0.08)))
            .overlay(RoundedRectangle(cornerRadius: height < 28 ? 6 : SD.Radius.button, style: .continuous)
                .strokeBorder(.white.opacity(0.12), lineWidth: 0.5))
            .opacity(enabled ? 1 : 0.45)
            .scaleEffect(configuration.isPressed ? 0.97 : 1)
            .animation(.easeOut(duration: configuration.isPressed ? 0.08 : 0.16), value: configuration.isPressed)
    }
}

struct SDLinkButton: ButtonStyle {
    var color: Color = SD.ink2
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.font(SD.Font.callout).foregroundStyle(color).opacity(configuration.isPressed ? 0.55 : 1)
    }
}

/// A key on a keyboard: the shortcut hint and the onboarding practice. Lit = blue ring (held).
struct SDKeycap: View {
    let text: String
    var lit = false
    var large = false
    var body: some View {
        Text(text)
            .font(.system(size: large ? 17 : 11, weight: .medium))
            .foregroundStyle(lit ? SD.blue : SD.ink2)
            .lineLimit(1)
            .padding(.horizontal, large ? 14 : 5)
            .frame(minWidth: large ? 46 : 18)
            .frame(height: large ? 40 : 18)
            .background(RoundedRectangle(cornerRadius: large ? 8 : SD.Radius.keycap, style: .continuous).fill(SD.paperRaised))
            .overlay(RoundedRectangle(cornerRadius: large ? 8 : SD.Radius.keycap, style: .continuous)
                .strokeBorder(lit ? SD.blue : SD.hairlineStrong, lineWidth: lit ? 1.5 : 0.5))
            .shadow(color: .black.opacity(0.06), radius: 0, y: large ? 1.5 : 0.5)
            .shadow(color: lit ? SD.blue.opacity(0.35) : .clear, radius: 6)
            .fixedSize()  // a chord ("⌃Space") is as wide as its text, never cut to one character
            .animation(SD.Motion.snappy, value: lit)
    }
}

/// One choice out of a few, as a sunken track with a raised selected segment that slides.
struct SDSegments: View {
    let choices: [(String, String)]
    @Binding var value: String
    var height: CGFloat = 26
    @Namespace private var ns

    var body: some View {
        HStack(spacing: 2) {
            ForEach(choices, id: \.0) { c in
                let on = value == c.0
                Button { value = c.0 } label: {
                    Text(c.1)
                        .font(.system(size: 12, weight: on ? .semibold : .regular))
                        .foregroundStyle(on ? SD.ink : SD.ink2)
                        .frame(maxWidth: .infinity)
                        .frame(height: height - 4)
                        .background {
                            if on {
                                RoundedRectangle(cornerRadius: SD.Radius.segment, style: .continuous)
                                    .fill(SD.paperRaised)
                                    .shadow(color: Color(red: 0.05, green: 0.06, blue: 0.25).opacity(0.10), radius: 1.2, y: 1)
                                    .matchedGeometryEffect(id: "seg", in: ns)
                            }
                        }
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(c.1)
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
        .padding(2)
        .background(RoundedRectangle(cornerRadius: SD.Radius.segment + 2, style: .continuous).fill(SD.paperSunken))
        .overlay(RoundedRectangle(cornerRadius: SD.Radius.segment + 2, style: .continuous).strokeBorder(SD.hairline, lineWidth: 0.5))
        .animation(SD.Motion.snappy, value: value)
    }
}

/// A small section title in ink3, sentence case.
struct SDSectionHeader: View {
    let text: String
    var trailing: AnyView? = nil
    var body: some View {
        HStack {
            Text(text).font(SD.Font.caption).foregroundStyle(SD.ink3)
            Spacer()
            trailing
        }
    }
}

/// Done / active / waiting / pending / failed, 16 pt.
enum SDStepStatus: String { case done, active, waiting, pending, failed, stopped }

/// A task's or step's mark, 16 pt box: landed = a solid blue dot with a short ground line under it, active = a
/// violet dot inside a breathing halo, waiting = an amber ring, pending = a small hollow ring, failed = a red slash,
/// stopped = a grey bar.
struct SDStepGlyph: View {
    let status: SDStepStatus
    var time: Double = 0
    var body: some View {
        ZStack {
            switch status {
            case .done:
                VStack(spacing: 2) {
                    Circle().fill(SD.blue).frame(width: 7, height: 7)
                    Capsule().fill(SD.blue.opacity(0.45)).frame(width: 9, height: 1.5)
                }
                .offset(y: 1.5)
            case .active:
                Circle().fill(SD.violet.opacity(0.16))
                    .scaleEffect(SD.Motion.reduce ? 1 : 0.8 + 0.2 * (0.5 + 0.5 * sin(time * 4)))
                Circle().fill(SD.violet).frame(width: 6, height: 6)
            case .waiting:
                Circle().strokeBorder(SD.amber, lineWidth: 1.8).frame(width: 10, height: 10)
            case .pending:
                Circle().strokeBorder(SD.ink3.opacity(0.7), lineWidth: 1).frame(width: 7, height: 7)
            case .failed:
                Capsule().fill(SD.red).frame(width: 2, height: 10).rotationEffect(.degrees(35))
            case .stopped:
                Capsule().fill(SD.ink2).frame(width: 9, height: 2)
            }
        }
        .frame(width: 16, height: 16)
        .accessibilityHidden(true)
    }
}

/// A switch tinted blue in every window state (the system switch greys out in an inactive panel).
struct SDSwitch: ToggleStyle {
    /// Track 30 × 18, knob 16 with a 1 pt inset: the knob travels 6 pt either side of the centre.
    private static let travel: CGFloat = 6

    func makeBody(configuration: Configuration) -> some View {
        let lit = configuration.isOn
        return Button { configuration.$isOn.wrappedValue = !lit } label: {
            Capsule()
                .fill(lit ? SD.blue : SD.ink.opacity(0.14))
                .frame(width: 30, height: 18)
                .overlay {
                    Circle().fill(.white)
                        .frame(width: 16, height: 16)
                        .shadow(color: .black.opacity(0.22), radius: 1.2, y: 0.6)
                        .offset(x: lit ? Self.travel : -Self.travel)
                }
                .animation(SD.Motion.snappy, value: lit)
        }
        .buttonStyle(.plain)
        .accessibilityValue(Text(lit ? "On" : "Off"))
    }
}

/// The text well: ask field, key field.
struct SDWell: ViewModifier {
    var focused = false
    var height: CGFloat = 38
    func body(content: Content) -> some View {
        content
            .frame(height: height)
            .background(RoundedRectangle(cornerRadius: SD.Radius.field, style: .continuous).fill(SD.paperSunken))
            .overlay(RoundedRectangle(cornerRadius: SD.Radius.field, style: .continuous)
                .strokeBorder(focused ? SD.blue.opacity(0.55) : SD.hairline, lineWidth: focused ? 1.5 : 0.5))
            .animation(.easeOut(duration: SD.Motion.fast), value: focused)
    }
}

extension View {
    func sdWell(focused: Bool = false, height: CGFloat = 38) -> some View { modifier(SDWell(focused: focused, height: height)) }
}

/// Seconds as a clock: 0:07, 12:40, 1:02:03.
func sdClock(_ s: Double) -> String {
    let n = max(0, Int(s))
    return n >= 3600 ? String(format: "%d:%02d:%02d", n / 3600, (n % 3600) / 60, n % 60) : String(format: "%d:%02d", n / 60, n % 60)
}

/// A step's duration: 0.8 s, 12 s, 3 min.
func sdDuration(ms: Double) -> String {
    let seconds = ms / 1000
    switch seconds {
    case ..<10: return String(format: "%.1f s", seconds)
    case ..<60: return "\(Int(seconds.rounded())) s"
    default: return "\(Int((seconds / 60).rounded())) min"
    }
}

/// "2 m", "3 h", "Mon".
func sdAgo(_ d: Date, now: Date = Date()) -> String {
    let minutes = Int(now.timeIntervalSince(d) / 60)
    switch minutes {
    case ..<1: return "now"
    case ..<60: return "\(minutes) m"
    case ..<(24 * 60): return "\(minutes / 60) h"
    default:
        let weekday = DateFormatter()
        weekday.dateFormat = "EEE"
        return weekday.string(from: d)
    }
}
