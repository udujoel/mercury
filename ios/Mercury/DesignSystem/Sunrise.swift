import SwiftUI

/// The sun from the app icon, as something that moves.
///
/// It rests half below the horizon, climbs clear of it while a briefing plays,
/// and swells with the hosts' voices. While a briefing is being fetched it
/// bobs, which says "on its way" without a spinner.
///
/// Under Reduce Motion it keeps its two positions, because they carry meaning,
/// and stops everything continuous.
struct Sunrise: View {
    @Environment(\.mercuryMotion) private var motion

    enum Phase { case resting, playing, waiting, low }

    let theme: DayTheme
    let phase: Phase
    /// The play or pause glyph. Nil where the sun is only a picture.
    var symbol: String?
    /// How loud the audio is this instant, 0 to 1. Read once a frame, so it is
    /// a closure over something that is not observed.
    var level: () -> Double = { 0 }
    var diameter: CGFloat = 156

    @State private var hasRisen = false

    private var isAlive: Bool { (phase == .playing || phase == .waiting) && motion.allowsAmbientMotion }

    /// How far the sun's centre sits above the horizon.
    private var height: CGFloat {
        guard hasRisen || motion.reduceMotion else { return -diameter }
        switch phase {
        case .resting: return 0
        case .playing: return diameter * 0.3
        case .waiting, .low: return -diameter * 0.16
        }
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: !isAlive)) { context in
            let time = context.date.timeIntervalSinceReferenceDate
            let voice = phase == .playing && isAlive ? level() : 0
            let bob = phase == .waiting && isAlive ? sin(time * 2.4) * 7 : 0
            ZStack {
                SunRays(count: 22, spin: isAlive ? time * 0.1 : 0, reach: voice)
                    .foregroundStyle(theme.sun.color)
                    .frame(width: diameter * 1.55, height: diameter * 1.55)
                Circle()
                    .fill(theme.sun.color)
                    .frame(width: diameter, height: diameter)
                    .scaleEffect(1 + voice * 0.07)
                glyph
            }
            .offset(y: bob)
        }
        .frame(width: diameter * 1.55, height: diameter * 1.55)
        // Centred on the horizon, which is the bottom of this view.
        .offset(y: diameter * 1.55 / 2 - height)
        .animation(motion.resolve(MercuryMotion.bounce), value: phase)
        .animation(motion.resolve(MercuryMotion.rise), value: hasRisen)
        .frame(maxWidth: .infinity)
        .frame(height: diameter * 1.12, alignment: .bottom)
        // Cut at the horizon and nowhere else: the spring that lifts the sun
        // overshoots, and a frame-sized clip sliced its top rays flat.
        .mask { Rectangle().padding([.top, .horizontal], -40) }
        .onAppear { hasRisen = true }
        .accessibilityHidden(true)
    }

    @ViewBuilder
    private var glyph: some View {
        if let symbol {
            Image(systemName: symbol)
                .font(.system(size: diameter * 0.27, weight: .black))
                .foregroundStyle(theme.glyph.color)
                .contentTransition(motion.reduceMotion ? .identity : .symbolEffect(.replace))
                // In the middle of the part you can see.
                .offset(y: phase == .playing ? 0 : -diameter * 0.24)
        }
    }
}

/// The rays, drawn in one pass rather than as twenty-two views.
private struct SunRays: View {
    let count: Int
    /// Radians.
    let spin: Double
    /// 0 to 1. Rays stretch with the voice.
    let reach: Double

    var body: some View {
        Canvas { context, size in
            let half = size.width / 2
            let inner = half * 0.77
            let outer = half * (0.88 + 0.08 * reach)
            var path = Path()
            for index in 0..<count {
                // Half a step round, so at rest no ray lies along the horizon.
                let angle = spin + (Double(index) + 0.5) / Double(count) * 2 * .pi
                let direction = CGPoint(x: cos(angle), y: sin(angle))
                path.move(to: CGPoint(x: half + direction.x * inner,
                                      y: half + direction.y * inner))
                path.addLine(to: CGPoint(x: half + direction.x * outer,
                                         y: half + direction.y * outer))
            }
            context.stroke(path, with: .foreground,
                           style: StrokeStyle(lineWidth: half * 0.055, lineCap: .round))
        }
    }
}

/// The two hosts, as two round shapes standing on an edge.
///
/// Whoever is speaking is large and moves with the voice. The other shrinks
/// and leans in. Paused, both sink out of the way.
struct HostsStage: View {
    @Environment(\.mercuryMotion) private var motion

    let theme: DayTheme
    /// 0 or 1. Nil before anyone has spoken.
    let speaking: Int?
    let isPlaying: Bool
    var level: () -> Double = { 0 }

    private var isAlive: Bool { isPlaying && motion.allowsAmbientMotion }

    var body: some View {
        GeometryReader { proxy in
            let full = min(proxy.size.height * 0.98, proxy.size.width * 0.42)
            TimelineView(.animation(minimumInterval: 1.0 / 30, paused: !isAlive)) { _ in
                let voice = isAlive ? level() : 0
                ZStack(alignment: .bottom) {
                    host(0, full: full, voice: voice)
                    host(1, full: full, voice: voice)
                }
                .frame(width: proxy.size.width, height: proxy.size.height, alignment: .bottom)
            }
        }
        .animation(motion.resolve(MercuryMotion.bounce), value: speaking)
        .animation(motion.resolve(MercuryMotion.bounce), value: isPlaying)
        .clipped()
        .accessibilityHidden(true)
    }

    private func host(_ index: Int, full: CGFloat, voice: Double) -> some View {
        let isSpeaking = speaking == index
        let size = full * (isSpeaking ? 1 : 0.6)
        let swell = isSpeaking ? voice : 0
        // The pair is centred: each stands half its own width, less a small
        // overlap, to its side of the point where they meet.
        let side: CGFloat = index == 0 ? -1 : 1
        let lean: CGFloat = speaking == nil ? 0 : (speaking == 1 ? -1 : 1)
        let meeting = full * 0.2 * lean
        return Circle()
            .fill(index == 0 ? theme.sun.color : theme.ink.color)
            .overlay {
                VoiceBars(level: swell, isQuiet: !isAlive)
                    .foregroundStyle(index == 0 ? theme.glyph.color : theme.ground.color)
                    .frame(width: size * 0.3, height: size * 0.42)
                    .opacity(isSpeaking && isPlaying ? 1 : 0)
            }
            .frame(width: size, height: size)
            // Squash and stretch, from the edge they stand on.
            .scaleEffect(x: 1 + swell * 0.05, y: 1 + swell * 0.1, anchor: .bottom)
            .rotationEffect(.degrees(isSpeaking || !isPlaying ? 0 : Double(-side) * 8),
                            anchor: .bottom)
            .offset(x: meeting + side * size * 0.46,
                    y: size * (isPlaying ? 0.1 : 0.45))
            .zIndex(isSpeaking ? 1 : 0)
    }
}

/// Three bars that move with the voice.
private struct VoiceBars: View {
    let level: Double
    let isQuiet: Bool

    private static let shape: [Double] = [0.62, 1, 0.74]

    var body: some View {
        GeometryReader { proxy in
            HStack(spacing: proxy.size.width * 0.18) {
                ForEach(Self.shape.indices, id: \.self) { index in
                    Capsule()
                        .frame(height: proxy.size.height * Self.shape[index]
                               * (isQuiet ? 0.6 : 0.35 + 0.65 * level))
                }
            }
            .frame(width: proxy.size.width, height: proxy.size.height)
        }
    }
}

/// A single burst of dots, for the end of a briefing.
struct Confetti: View {
    @Environment(\.mercuryMotion) private var motion

    let theme: DayTheme
    /// Counts up. Each change is one burst.
    let trigger: Int

    nonisolated private static let count = 18

    var body: some View {
        if motion.allowsAmbientMotion {
            Color.clear
                .keyframeAnimator(initialValue: 0.0, trigger: trigger) { _, progress in
                    ZStack {
                        ForEach(0..<Self.count, id: \.self) { dot($0, progress: progress) }
                    }
                } keyframes: { _ in
                    // The player is still sliding away when this is triggered.
                    LinearKeyframe(0, duration: 0.45)
                    // Not a cubic: that takes its end speed from the keyframe
                    // after it, and the drop to zero threw the dots off screen.
                    LinearKeyframe(1, duration: 1.1, timingCurve: .easeOut)
                    MoveKeyframe(0)
                }
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
    }

    nonisolated private func dot(_ index: Int, progress: Double) -> some View {
        // Fanned over the upper half, since the sun sits on a horizon.
        let angle = Double.pi * (1 + (Double(index) + 0.5) / Double(Self.count))
        // From the sun's edge, or the yellow ones are lost against it.
        let distance = 74 + progress * (index.isMultiple(of: 2) ? 150 : 100)
        return Circle()
            .fill(index.isMultiple(of: 3) ? theme.ink.color : theme.sun.color)
            .frame(width: index.isMultiple(of: 2) ? 12 : 8)
            .offset(x: cos(angle) * distance,
                    y: sin(angle) * distance + progress * progress * 60)
            .opacity(progress == 0 ? 0 : 1 - progress * progress * progress)
    }
}

#Preview("Week") {
    ScrollView {
        ForEach(1..<8) { day in
            let theme = DayTheme.theme(weekday: day)
            VStack(spacing: 0) {
                Sunrise(theme: theme, phase: day.isMultiple(of: 2) ? .playing : .resting,
                        symbol: "play.fill")
                HostsStage(theme: theme, speaking: day % 2, isPlaying: true)
                    .frame(height: 150)
            }
            .background(theme.ground.color)
        }
    }
}
