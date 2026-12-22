import SwiftUI

/// The one primary action on Home.
///
/// One card in the day's colour, and all of it is the play button. The sun on
/// it is the state: half risen when there is something to play, up and moving
/// with the hosts' voices while it plays, bobbing below the horizon while it
/// is being fetched. The horizon is the briefing itself, drawn as one bar per
/// chapter.
///
/// Loading and failing are shown here as well, by the control that fetches,
/// rather than somewhere else on the page. A failure is on plain paper: the
/// sun promises something to listen to.
struct TodaysBriefingCard: View {
    @Environment(\.dayTheme) private var theme
    @Environment(\.mercuryMotion) private var motion

    /// "Today's briefing", usually — but Home passes the actual day when
    /// what is on the device is older than today. A card that says "Today's"
    /// over yesterday's runtime is the kind of confident wrongness that costs
    /// trust in everything else on the page.
    let title: String
    let state: LoadState
    let summary: String?
    let isPlaying: Bool
    /// Heard to the end, and not started again since.
    var isFinished: Bool = false
    /// A rebuild landed and has not been looked at yet.
    ///
    /// A badge and a line naming what changed. A badge alone says
    /// "something"; the point of the rebuild is that THIS briefing is not the
    /// one you already heard.
    var isFresh: Bool = false
    /// What this briefing was made without, as a sentence — see
    /// `BriefingHealth`. Nil on a healthy morning, which is most of them.
    var notice: String? = nil
    /// The shape of the briefing, drawn under the title. Empty before there
    /// is a manifest, and then nothing is drawn.
    var chapters: [BriefingChapters.Chapter] = []
    var positionMs: () -> Int = { 0 }
    /// How loud the hosts are this instant, 0 to 1.
    var level: () -> Double = { 0 }
    let onPlay: () -> Void
    let onRetry: () -> Void

    var body: some View {
        Group {
            if case .failed(let message) = state {
                failure(HomeErrorPresentation.present(message))
                    .padding(MercurySpace.gutter)
                    .mercuryCard(.raised)
            } else {
                action
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .animation(motion.resolve(MercuryMotion.present), value: isFresh)
        .accessibilityElement(children: .contain)
        // VoiceOver gets the fact in words: "your briefing was rebuilt" is
        // the whole message.
        .accessibilityHint(isFresh ? "Rebuilt since you last listened" : "")
    }

    // MARK: - Ready / loading

    private var action: some View {
        Button(action: onPlay) {
            VStack(alignment: .leading, spacing: 0) {
                words
                Sunrise(theme: theme, phase: phase, symbol: symbol, level: level)
                    .padding(.top, MercurySpace.snug)
                horizon
            }
            .padding(MercurySpace.generous)
            .frame(maxWidth: .infinity, alignment: .leading)
            // Full-strength ink throughout. These grounds are bright, and
            // dimmed text on them is the first thing to fail contrast.
            .foregroundStyle(theme.ink.color)
            .dayCard(theme)
        }
        .buttonStyle(.mercuryPress)
        .animation(motion.resolve(MercuryMotion.reposition), value: theme)
        .disabled(isLoading)
        .accessibilityLabel(isPlaying ? "\(title), playing" : "Play \(title.lowercased())")
        .accessibilityValue(isLoading ? subtitle
                            : [subtitle, notice].compactMap { $0 }.joined(separator: ". "))
    }

    private var words: some View {
        VStack(alignment: .leading, spacing: MercurySpace.tight) {
            if isFresh {
                Text("New")
                    .font(MercuryType.chapterTab)
                    .foregroundStyle(theme.glyph.color)
                    .padding(.horizontal, MercurySpace.base)
                    .padding(.vertical, MercurySpace.tight)
                    .background(theme.sun.color, in: Capsule())
                    .padding(.bottom, MercurySpace.tight)
            }
            Text(title)
                .font(MercuryType.greeting)
                .multilineTextAlignment(.leading)
            HStack(spacing: MercurySpace.snug) {
                // The bobbing sun says this, except to someone who has asked
                // for nothing to bob.
                if isLoading, motion.reduceMotion {
                    ProgressView().tint(theme.ink.color)
                }
                Text(subtitle)
                    .font(MercuryType.chapterTab)
                    .multilineTextAlignment(.leading)
            }
            // The briefing shipped and is worth playing (rule 7); this says
            // what it lacks so nobody waits for a segment that is not coming.
            if let notice, !isLoading {
                Label(notice, systemImage: "info.circle")
                    .font(MercuryType.figureCaption)
                    .multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, MercurySpace.tight)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private var horizon: some View {
        if chapters.isEmpty {
            Capsule().frame(height: ChapterProgress.height)
        } else {
            ChapterProgress(chapters: chapters, positionMs: positionMs, ink: theme.ink.color)
        }
    }

    private var subtitle: String {
        if isLoading { return "Getting today's briefing…" }
        if isFinished { return "All caught up. Tap to play it again" }
        if isFresh { return "Rebuilt from your latest mail" }
        // No summary means no manifest yet — the honest line is an
        // invitation, not an invented runtime.
        return summary ?? "Tap to play"
    }

    private var isLoading: Bool { state == .loading }

    private var phase: Sunrise.Phase {
        isLoading ? .waiting : (isPlaying ? .playing : .resting)
    }

    private var symbol: String? {
        if isLoading { return nil }
        if isPlaying { return "pause.fill" }
        return isFinished ? "arrow.counterclockwise" : "play.fill"
    }

    // MARK: - Failure

    private func failure(_ presentation: HomeErrorPresentation) -> some View {
        VStack(alignment: .leading, spacing: MercurySpace.base) {
            Text(presentation.headline)
                .font(MercuryType.cardBody)
                .foregroundStyle(MercuryColor.ink.color)
                .fixedSize(horizontal: false, vertical: true)

            if let detail = presentation.detail {
                Text(detail)
                    .font(MercuryType.caption)
                    .foregroundStyle(MercuryColor.inkFaint.color)
                    .lineLimit(3)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Button(action: onRetry) {
                Text("Try again")
                    .font(MercuryType.chapterTab)
                    .foregroundStyle(MercuryColor.accent.color)
                    .frame(minHeight: 44)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Try again")
            .accessibilityHint("Fetches today's briefing again")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
    }
}

// MARK: - Chapters

/// The briefing's segments as lengths, for the bar on the card.
///
/// Pure and separate from the view for the same reason as `BriefingDigest`.
enum BriefingChapters {
    struct Chapter: Identifiable, Equatable {
        let startMs: Int
        let endMs: Int

        /// Unique, because zero-length chapters are dropped below.
        var id: Int { startMs }
        var lengthMs: Int { endMs - startMs }

        /// How much of this chapter has been heard, 0 to 1.
        func fill(atMs ms: Int) -> Double {
            guard lengthMs > 0 else { return 0 }
            return min(max(Double(ms - startMs) / Double(lengthMs), 0), 1)
        }
    }

    static func chapters(in manifest: BriefingManifest?) -> [Chapter] {
        guard let manifest else { return [] }
        return chapters(starts: manifest.segments.map(\.startMs),
                        durationMs: manifest.durationMs)
    }

    static func chapters(starts: [Int], durationMs: Int) -> [Chapter] {
        let sorted = starts.sorted()
        return sorted.enumerated().compactMap { index, start in
            let end = index + 1 < sorted.count ? sorted[index + 1] : durationMs
            return end > start ? Chapter(startMs: start, endMs: end) : nil
        }
    }

    /// Each chapter's width, sharing what the gaps leave in proportion to
    /// its length.
    static func widths(_ chapters: [Chapter], total: CGFloat, gap: CGFloat) -> [CGFloat] {
        let length = chapters.reduce(0) { $0 + $1.lengthMs }
        guard length > 0 else { return [] }
        let usable = max(total - gap * CGFloat(chapters.count - 1), 0)
        return chapters.map { usable * CGFloat($0.lengthMs) / CGFloat(length) }
    }
}

/// One capsule per chapter, filling as the briefing plays.
///
/// Shows the shape of the morning before you press play, and how far in you
/// are afterwards. Decorative to VoiceOver: the card already says the length
/// and the player says the position.
struct ChapterProgress: View {
    let chapters: [BriefingChapters.Chapter]
    /// Called in `body`, so playback ticks redraw this and nothing above it.
    let positionMs: () -> Int

    let ink: Color

    static let height: CGFloat = 8
    private static let gap: CGFloat = 4

    var body: some View {
        let position = positionMs()
        GeometryReader { proxy in
            let widths = BriefingChapters.widths(
                chapters, total: proxy.size.width, gap: Self.gap)
            HStack(spacing: Self.gap) {
                ForEach(Array(chapters.enumerated()), id: \.element.id) { index, chapter in
                    let width = index < widths.count ? widths[index] : 0
                    ZStack(alignment: .leading) {
                        Rectangle().fill(ink.opacity(0.3))
                        Rectangle()
                            .fill(ink)
                            .frame(width: width * chapter.fill(atMs: position))
                    }
                    .frame(width: width)
                    .clipShape(Capsule())
                }
            }
        }
        .frame(height: Self.height)
        .accessibilityHidden(true)
    }
}

#Preview("Ready") {
    VStack(spacing: 20) {
        TodaysBriefingCard(title: "Today's briefing", state: .ready,
                           summary: "6 min · 14 sources", isPlaying: false,
                           chapters: BriefingChapters.chapters(
                               starts: [0, 20_000, 60_000, 150_000, 330_000],
                               durationMs: 360_000),
                           positionMs: { 100_000 },
                           onPlay: {}, onRetry: {})
        TodaysBriefingCard(title: "Today's briefing", state: .loading, summary: nil,
                           isPlaying: false, onPlay: {}, onRetry: {})
        // The 2026-09-01 morning, with the OAuth token expired.
        TodaysBriefingCard(title: "Today's briefing", state: .ready,
                           summary: "4 min · 9 sources", isPlaying: false,
                           notice: BriefingHealth.notice(for: ["email", "calendar"]),
                           onPlay: {}, onRetry: {})
        // What Home shows when the cron has not run and the only briefing on
        // the device is older than today.
        TodaysBriefingCard(title: "Thursday's briefing", state: .ready,
                           summary: "8 min · 11 sources",
                           isPlaying: false, onPlay: {}, onRetry: {})
        TodaysBriefingCard(title: "Today's briefing",
                           state: .failed("Network error: Error Domain=NSURLErrorDomain Code=-1009"),
                           summary: nil, isPlaying: false, onPlay: {}, onRetry: {})
    }
    .padding()
    .background(MercuryColor.surface.color)
}
