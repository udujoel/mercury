import SwiftUI

/// The bar pinned to the bottom of Home while a briefing is loaded.
///
/// The bug it fixes: leaving the player restarted the briefing. Not because
/// playback stopped — `PlaybackCoordinator` keeps going, and the audio
/// session survives the screen — but because the only way back in was the
/// greeting card, and that card called `AppState.playBriefing()`, which
/// re-fetches, re-downloads and calls `playback.load(…)`, resetting position
/// to zero. Huxe's rule is that playback survives leaving the screen; the
/// coordinator already honoured it and the navigation did not.
///
/// So this bar does not play anything. It shows what is playing and taps
/// through to the player.
struct MiniPlayerBar: View {
    @Environment(\.mercuryMotion) private var motion
    @Environment(\.dynamicTypeSize) private var typeSize

    let manifest: BriefingManifest
    let playback: PlaybackCoordinator
    let onOpen: () -> Void

    private var progress: Double {
        PlayerTransport.progress(positionMs: playback.positionMs,
                                 durationMs: manifest.durationMs)
    }

    /// The chapter being spoken, or the first one before playback starts —
    /// never a hardcoded "Briefing".
    private var title: String {
        playback.currentSegment?.label
            ?? manifest.segment(containing: playback.positionMs)?.label
            ?? manifest.segments.first?.label
            ?? "Today's briefing"
    }

    /// The bar's height at default text sizes. A minimum, not a fixed
    /// height: the title scales with Dynamic Type, and a fixed one would
    /// let it spill out of the capsule at the accessibility sizes.
    private static let height: CGFloat = 60

    var body: some View {
        Button(action: onOpen) {
            HStack(spacing: MercurySpace.base) {
                disc

                // Hierarchical styles, not the ink tokens. The tokens
                // follow the system appearance only, and glass changes its
                // own lightness with what scrolls under it: over a dark
                // photo card in light mode it darkens while `ink` stays
                // near-black. `.primary` and `.secondary` get the
                // vibrancy pass on glass and on the material fallback.
                Text(title)
                    .font(MercuryType.rowTitle)
                    .foregroundStyle(.primary)
                    .lineLimit(1)
                    // Shrinks before it breaks: "Weather" was "Weat / her".
                    .minimumScaleFactor(0.5)

                Spacer(minLength: MercurySpace.snug)

                // The ring says it too, and at these sizes the title needs
                // the width.
                if !typeSize.isAccessibilitySize {
                    Text(PlayerTransport.timecode(ms: playback.positionMs))
                        .font(MercuryType.timecode)
                        .foregroundStyle(.secondary)
                }
            }
            // Tighter on the side the disc is on, so it sits in the capsule's
            // round end with the same margin all the way round.
            .padding(.leading, MercurySpace.snug)
            .padding(.trailing, MercurySpace.gutter)
            .padding(.vertical, MercurySpace.snug)
            .frame(maxWidth: .infinity)
            .frame(minHeight: Self.height)
        }
        // A floating glass capsule over the page, where it used to be an
        // opaque strip ruled off from it. The page fades out just above it
        // (`pageFade`), which still says there is more below. The style draws
        // the glass, so the whole capsule is the button.
        .buttonStyle(.mercuryGlassCapsule)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(title), \(PlayerTransport.spoken(ms: playback.positionMs)) played")
        .accessibilityHint("Opens the player")
        .accessibilityAddTraits(.isButton)
        // Outside the button, so a tap in the margin is a tap on the page.
        // The page gutter, so the capsule lines up with the cards above it.
        .mercuryGutter()
        // `snug` rather than `tight`: on a Home-button iPhone there is no
        // bottom safe area, and 4pt left the capsule nearly on the bezel.
        .padding(.bottom, MercurySpace.snug)
        .background { pageFade }
        // A slide with no fade, if the insertion is ever animated: nothing
        // at the call site wraps it in an animation today, so the bar
        // appears without one. Glass under partial opacity stops refracting,
        // so a fading bar would spend its entrance as a flat grey shape.
        .transition(.move(edge: .bottom))
        .animation(motion.resolve(MercuryMotion.present), value: manifest.briefingId)
    }

    /// How far above the bar the page starts to fade.
    private static let fadeHeight: CGFloat = 32

    /// The page fading to paper before it reaches the glass.
    ///
    /// Glass bends what is behind it, and what is behind it here is mostly
    /// text: a line of the lead story showed through the bar's top edge.
    /// iOS 26's own effect (`safeAreaBar`, `.soft`) was tried on the
    /// simulator, and it only starts at that edge, so the line stayed
    /// legible. This is solid by the time the bar begins, and it is the same
    /// on every iOS version. Solid, because at 96% a bold headline could
    /// still be made out.
    private var pageFade: some View {
        VStack(spacing: 0) {
            LinearGradient(colors: [MercuryColor.surface.color.opacity(0),
                                    MercuryColor.surface.color],
                           startPoint: .top, endPoint: .bottom)
                .frame(height: Self.fadeHeight)
            MercuryColor.surface.color
        }
        .padding(.top, -Self.fadeHeight)
        .ignoresSafeArea(edges: .bottom)
        // Paint only: a tap above the bar still belongs to the page.
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }

    /// The day's sun in miniature: a disc that moves with the voice, inside a
    /// ring that fills as the briefing plays.
    ///
    /// The colours are those of the briefing in the engine, which is not the
    /// one on screen while another day is being browsed.
    private var disc: some View {
        let theme = DayTheme.theme(briefingId: manifest.briefingId)
        let isMoving = playback.isPlaying && motion.allowsAmbientMotion
        let voice = playback.voice
        return ZStack {
            Circle().stroke(.quaternary, lineWidth: 3)
            Circle()
                .trim(from: 0, to: progress)
                .stroke(.primary, style: StrokeStyle(lineWidth: 3, lineCap: .round))
                .rotationEffect(.degrees(-90))
            TimelineView(.animation(minimumInterval: 1.0 / 30, paused: !isMoving)) { _ in
                Circle()
                    .fill(theme.ground.color)
                    .frame(width: 32, height: 32)
                    .scaleEffect(isMoving ? 0.88 + voice.level * 0.16 : 1)
            }
            Image(systemName: playback.isPlaying ? "waveform" : "play.fill")
                .font(.system(size: 13, weight: .black))
                .foregroundStyle(theme.ink.color)
                .contentTransition(motion.reduceMotion ? .identity : .symbolEffect(.replace))
        }
        .frame(width: 41, height: 41)
        .padding(1.5)
        .accessibilityHidden(true)
    }
}
