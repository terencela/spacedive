// Third-party code under the MIT License. Copyright notice and license: THIRD-PARTY-NOTICES.md.
//
// The companion's views: the spark and its state effects, the label pill, the countdown pill, and the pulsing
// outline around the control it is about to use.
import SwiftUI

/// Spacedive's arrow, the app icon's pointer: a straight tip, two straight wings, a notch between them. In a
/// 28 pt box the tip (the hotspot) sits at (3, 3); the tip-to-notch axis runs 57 degrees below +x, the wings
/// 20.5 degrees either side of it, 21 pt long; the notch sits 0.74 of the way down the axis.
struct SpacediveArrow: Shape {
    static func corners(in rect: CGRect) -> (tip: CGPoint, wingA: CGPoint, notch: CGPoint, wingB: CGPoint) {
        let k = rect.width / 28
        let tip = CGPoint(x: rect.minX + 3 * k, y: rect.minY + 3 * k)
        func ray(_ deg: Double, _ len: CGFloat) -> CGPoint {
            CGPoint(x: tip.x + CGFloat(cos(deg * .pi / 180)) * len * k, y: tip.y + CGFloat(sin(deg * .pi / 180)) * len * k)
        }
        return (tip, ray(57 - 20.5, 21), ray(57, 21 * 0.74), ray(57 + 20.5, 21))
    }

    func path(in rect: CGRect) -> Path {
        let c = Self.corners(in: rect)
        var p = Path()
        p.addLines([c.tip, c.wingA, c.notch, c.wingB])
        p.closeSubpath()
        return p
    }
}

/// One half of the arrow, split along the tip-to-notch axis: a lit half and a shaded half give it a crisp fold.
struct SpacediveArrowHalf: Shape {
    var lit: Bool
    func path(in rect: CGRect) -> Path {
        let c = SpacediveArrow.corners(in: rect)
        var p = Path()
        p.addLines([c.tip, lit ? c.wingA : c.wingB, c.notch])
        p.closeSubpath()
        return p
    }
}

/// Design.swift's brand mark still names the old type; it now draws the arrow.

/// Inside the arrow, only where words would be too slow: "?" while it asks you, a raised hand once you have the
/// controls, a cross when it is stuck. Landing has its burst instead of a mark.
private struct CompanionGlyph: View {
    let state: CompanionState
    var body: some View {
        Group {
            switch state {
            case .asking:
                Text("?").font(.system(size: 10, weight: .heavy)).foregroundStyle(CompanionTheme.Palette.amber)
            case .yielded:
                Image(systemName: "hand.raised.fill").font(.system(size: 7, weight: .bold))
                    .foregroundStyle(CompanionTheme.Palette.amber)
            case .stuck:
                Image(systemName: "xmark").font(.system(size: 7, weight: .heavy))
            default:
                EmptyView()
            }
        }
        .foregroundStyle(.white)
        .scaleEffect(0.8)
        .position(x: 9.6, y: 13.2)
        .transition(.scale(scale: 0.6).combined(with: .opacity))
    }
}

/// The spark with its state effects. 28 × 28, tip at (3, 3).
struct CompanionBody: View {
    let state: CompanionState
    var micLevel: Double = 0
    var time: Double = 0
    var breath: Double = 0
    var burst: Double?  // seconds since a done burst started

    private var glow: (Color, CGFloat, CGFloat) {
        let p = CompanionTheme.Palette.self
        switch state {
        case .asking, .yielded: return (p.mutedDeep.opacity(0.35), 6, 3)
        case .stuck: return (p.red.opacity(0.4), 6, 4)
        case .acting: return (p.violet.opacity(0.6), 11, 5)
        default: return (p.violet.opacity(0.5), 6, 2)
        }
    }

    var body: some View {
        let reduce = CompanionTheme.Motion.reduce
        let p = CompanionTheme.Palette.self
        let colors = state.gradient
        ZStack {
            if state == .hearing {
                // A thin ring around the tip that widens with your voice, and a short light orbiting it.
                let d = 12 + 22 * micLevel
                Circle().stroke(p.blue.opacity(reduce ? 0.25 + 0.5 * micLevel : 0.6), lineWidth: 1.1)
                    .frame(width: d, height: d)
                    .position(x: 3, y: 3)
                if !reduce {
                    Circle().trim(from: 0, to: 0.18)
                        .stroke(LinearGradient(colors: [p.violet.opacity(0), p.violet], startPoint: .leading, endPoint: .trailing),
                                style: StrokeStyle(lineWidth: 1.6, lineCap: .round))
                        .frame(width: d + 7, height: d + 7)
                        .rotationEffect(.degrees(time.truncatingRemainder(dividingBy: 1.6) / 1.6 * 360))
                        .position(x: 3, y: 3)
                }
            }
            if let b = burst, b < 0.6 {
                Circle().stroke(p.green, lineWidth: 1.6)
                    .frame(width: 10 + 34 * (b / 0.6), height: 10 + 34 * (b / 0.6))
                    .opacity(0.55 * (1 - b / 0.6))
                    .position(x: 3, y: 3)
            }
            SpacediveArrowHalf(lit: true)
                .fill(LinearGradient(colors: [colors[0], colors[1]], startPoint: .topLeading, endPoint: .bottomTrailing))
            SpacediveArrowHalf(lit: false)
                .fill(LinearGradient(colors: [colors[1], colors[2]], startPoint: .top, endPoint: .bottom))
            if state == .reading && !reduce {
                CompanionShimmer(time: time).frame(width: 28, height: 28).clipped().mask(SpacediveArrow())
            }
            SpacediveArrow()
                .stroke(p.ink.opacity(CompanionTheme.increaseContrast ? 0.7 : 0.28),
                        style: StrokeStyle(lineWidth: CompanionTheme.increaseContrast ? 1.4 : 0.6, lineJoin: .miter))
            CompanionGlyph(state: state)
        }
        .frame(width: 28, height: 28)
        .compositingGroup()
        .shadow(color: glow.0, radius: glow.1, y: glow.2)
        .scaleEffect(1 + 0.028 * (state == .hearing ? 0 : breath), anchor: UnitPoint(x: 3 / 28, y: 3 / 28))
        .animation(.easeInOut(duration: CompanionTheme.Motion.fast), value: state)
        .accessibilityHidden(true)
    }
}

/// A light band sweeping across at 115° every 1.1 s.
private struct CompanionShimmer: View {
    let time: Double
    var body: some View {
        let phase = time.truncatingRemainder(dividingBy: 1.1) / 1.1
        LinearGradient(colors: [.clear, .white.opacity(0.8), CompanionTheme.Palette.sky.opacity(0.5), .clear],
                       startPoint: .leading, endPoint: .trailing)
            .frame(width: 14, height: 48)
            .rotationEffect(.degrees(25))
            .offset(x: -24 + 48 * CGFloat(phase))
            .frame(width: 28, height: 28)
    }
}

/// Glass that honours Reduce Transparency and Increase Contrast.
private struct CompanionSurface<S: Shape>: ViewModifier {
    let shape: S
    func body(content: Content) -> some View {
        let solid = CompanionTheme.reduceTransparency || CompanionTheme.increaseContrast || CompanionTheme.solidSurfaces
        let p = CompanionTheme.Palette.self
        content
            .background {
                if solid {
                    shape.fill(p.surface)
                } else {
                    shape.fill(.ultraThinMaterial).overlay(shape.fill(p.materialTint))
                }
            }
            .overlay(shape.stroke(CompanionTheme.increaseContrast ? p.ink.opacity(0.35) : p.hairline,
                                  lineWidth: CompanionTheme.increaseContrast ? 1 : 0.5))
            .shadow(color: Color(red: 0.05, green: 0.06, blue: 0.25).opacity(0.22), radius: 10, y: 5)  // a navy glow, not a grey shadow
            .shadow(color: Color(red: 0.18, green: 0.42, blue: 1.0).opacity(0.18), radius: 2)
    }
}

extension View {
    fileprivate func companionSurface<S: Shape>(_ shape: S) -> some View { modifier(CompanionSurface(shape: shape)) }
}

/// What the arrow is doing, in a few words. While it works, an "esc" key at the end stops it (click or press).
/// Reading the screen sweeps a light through the words.
struct CompanionLabelPill: View {
    let state: CompanionState
    let text: String
    var time: Double = 0
    var onStop: () -> Void

    private var busy: Bool { state == .acting || state == .reading }

    var body: some View {
        HStack(spacing: 8) {
            label
            if busy {
                Button(action: onStop) {
                    Text("esc").font(.system(size: 10, weight: .medium)).foregroundStyle(CompanionTheme.Palette.ink2)
                        .padding(.horizontal, 5).frame(height: 16)
                        .background(RoundedRectangle(cornerRadius: 4, style: .continuous)
                            .strokeBorder(CompanionTheme.Palette.ink.opacity(0.22), lineWidth: 0.8))
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("Stop (Esc)")
                .accessibilityLabel("Stop now")
            }
        }
        .padding(.leading, 11)
        .padding(.trailing, busy ? 6 : 11)
        .frame(height: 26)
        .companionSurface(RoundedRectangle(cornerRadius: 9, style: .continuous))
        .fixedSize()
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Spacedive, \(text)")
    }

    @ViewBuilder private var label: some View {
        let color = CompanionTheme.Palette.ink  // the arrow carries the colour; the words stay ink
        let t = Text(text).font(CompanionTheme.Typography.label).foregroundStyle(color).lineLimit(1)
        if state == .reading && !CompanionTheme.Motion.reduce {
            let phase = time.truncatingRemainder(dividingBy: 1.4) / 1.4
            t.overlay(
                LinearGradient(stops: [.init(color: .clear, location: max(0, phase - 0.22)),
                                       .init(color: CompanionTheme.Palette.violet.opacity(0.9), location: phase),
                                       .init(color: .clear, location: min(1, phase + 0.22))],
                               startPoint: .leading, endPoint: .trailing)
                    .mask(t)
            )
        } else {
            t
        }
    }
}

/// The question by the pointer before a risky step: "Send to Lena?", the first words of what goes out, No and
/// Yes, go. An amber line along the foot drains; running out is no. Hovering holds the clock.
struct CompanionAskCard: View {
    let summary: String
    var preview: String = ""
    let remaining: Double
    let total: Double
    var hovering = false
    var onApprove: () -> Void
    var onCancel: () -> Void

    var body: some View {
        let secs = Int(remaining.rounded(.up))
        let p = CompanionTheme.Palette.self
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(summary.hasSuffix("?") ? summary : summary + "?")
                    .font(CompanionTheme.Typography.label).foregroundStyle(p.ink).lineLimit(1)
                Spacer(minLength: 6)
                Text(hovering ? "holding" : "\(secs) s").font(CompanionTheme.Typography.callout.monospacedDigit())
                    .foregroundStyle(p.ink2)
            }
            if !preview.isEmpty {
                Text("\u{201C}\(preview)\u{201D}").font(CompanionTheme.Typography.callout).foregroundStyle(p.ink2)
                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 6) {
                Button("No", action: onCancel).buttonStyle(CompanionAnswerButton(color: p.ink, strong: false))
                Button("Yes, go", action: onApprove).buttonStyle(CompanionAnswerButton(color: p.blue, strong: true))
            }
        }
        .padding(.horizontal, 11).padding(.top, 9).padding(.bottom, 11)
        .frame(width: 236, alignment: .leading)
        .overlay(alignment: .bottomLeading) {
            GeometryReader { g in
                Capsule().fill(p.amber.opacity(hovering ? 0.5 : 0.9))
                    .frame(width: max(0, (g.size.width - 22) * (total > 0 ? remaining / total : 0)), height: 2)
                    .offset(x: 11, y: g.size.height - 5)
            }
        }
        .companionSurface(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .fixedSize(horizontal: false, vertical: true)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Spacedive asks: \(summary)? \(preview). \(secs) seconds to answer, or it will not happen.")
        .accessibilityAction(named: "No", onCancel)
        .accessibilityAction(named: "Yes, go", onApprove)
    }
}

private struct CompanionAnswerButton: ButtonStyle {
    let color: Color
    let strong: Bool
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(CompanionTheme.Typography.label)
            .foregroundStyle(color)
            .padding(.horizontal, 10)
            .frame(height: 22)
            .background(RoundedRectangle(cornerRadius: 6, style: .continuous)
                .fill(strong ? color.opacity(configuration.isPressed ? 0.22 : 0.12) : CompanionTheme.Palette.ink.opacity(configuration.isPressed ? 0.12 : 0.05)))
            .contentShape(Rectangle())
            .scaleEffect(configuration.isPressed ? 0.96 : 1)
    }
}

/// The control the arrow is about to use: five nested strokes fading outward plus a crisp edge, breathing
/// every 0.75 s. Driven by the model's clock (no repeatForever animation that keeps running offscreen).
struct CompanionControlGlow: View {
    let size: CGSize
    let time: Double
    let color: Color

    var body: some View {
        let reduce = CompanionTheme.Motion.reduce
        let pulse = reduce ? 1 : (1 - cos(2 * .pi * time / 1.5)) / 2  // 0.75 s in, 0.75 s out
        let radius = min(max(min(size.width, size.height) * 0.05, 10), 30)
        let opacities = (0..<5).map { 0.6 * pow(0.62, Double($0)) }  // each ring a little more than half as bright as the one inside
        ZStack {
            ForEach(0..<5, id: \.self) { i in
                let inset = CGFloat(i) * 5
                RoundedRectangle(cornerRadius: max(3, radius - inset * 0.3), style: .continuous)
                    .inset(by: -inset)
                    .stroke(color.opacity(opacities[i]), lineWidth: CGFloat(5 - i))
            }
            RoundedRectangle(cornerRadius: radius, style: .continuous).stroke(color.opacity(0.78), lineWidth: 1.4)
        }
        .frame(width: size.width, height: size.height)
        .blur(radius: reduce ? 0.2 : 0.9 - 0.45 * pulse)
        .opacity(reduce ? 0.82 : 0.68 + 0.24 * pulse)
        .compositingGroup()
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}
