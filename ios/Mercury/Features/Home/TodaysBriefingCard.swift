import SwiftUI

/// The one primary action on Home.
///
/// It replaces `BriefingCard`, which was the front card of the fanned deck
/// and carried the greeting, a blurred ambient wash and an animating waveform
/// pill. The greeting is now the page's own headline, the wash went with the
/// dark register, and this is left doing one job: a big, obvious, single tap
/// to the thing you opened the app for.
///
/// It also absorbs the loading and error states, which used to float over the
/// deck as an `ultraThinMaterial` spinner and a red debug dump pinned to the
/// bottom of the screen. Putting them here means the state of the briefing is
/// shown by the control that fetches it, rather than somewhere else on the
/// page.
struct TodaysBriefingCard: View {
    @Environment(\.dynamicTypeSize) private var typeSize

    /// "Today's briefing", usually — but Home passes the actual day when
    /// what is on the device is older than today. A card that says "Today's"
    /// over yesterday's runtime is the kind of confident wrongness that costs
    /// trust in everything else on the page.
    let title: String
    let state: LoadState
    let summary: String?
    let isPlaying: Bool
    /// A rebuild landed and has not been looked at yet.
    ///
    /// Drawn as a ring in the day's accent plus a line naming what changed,
    /// rather than a dot or a badge. A badge says "something"; the point of
    /// the rebuild is that THIS briefing is not the one you already heard,
    /// and the card itself is the thing that changed.
    var isFresh: Bool = false
    /// What this briefing was made without, as a sentence — see
    /// `BriefingHealth`. Nil on a healthy morning, which is most of them.
    var notice: String? = nil
    /// The shape of the briefing, drawn under the title. Empty before there
    /// is a manifest, and then nothing is drawn.
    var chapters: [BriefingChapters.Chapter] = []
    var positionMs: () -> Int = { 0 }
    let onPlay: () -> Void
    let onRetry: () -> Void

    var body: some View {
        Group {
            if case .failed(let message) = state {
                failure(HomeErrorPresentation.present(message))
            } else {
                action
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(MercurySpace.gutter)
        // Tinted, because it is what the page is for, and with the same seed
        // as the player's page so opening it keeps the colour. The wash is
        // always there; the ring below is what says "this one is new".
        .mercuryCard(.raised, tintSeed: "briefing")
        .overlay {
            if isFresh {
                RoundedRectangle(cornerRadius: MercuryColor.cardCornerRadius,
                                 style: .continuous)
                    .strokeBorder(MercuryColor.accent.color, lineWidth: 2)
            }
        }
        .animation(.easeOut(duration: 0.35), value: isFresh)
        .accessibilityElement(children: .contain)
        // VoiceOver gets the fact in words. A ring is invisible to it, and
        // "your briefing was rebuilt" is the whole message.
        .accessibilityHint(isFresh ? "Rebuilt since you last listened" : "")
    }

    // MARK: - Ready / loading

    private var action: some View {
        Button(action: onPlay) {
            VStack(alignment: .leading, spacing: MercurySpace.comfortable) {
                layout {
                    glyph
                    VStack(alignment: .leading, spacing: MercurySpace.tight) {
                        Text(title)
                            .font(MercuryType.headline)
                            .foregroundStyle(MercuryColor.ink.color)
                            .multilineTextAlignment(.leading)
                        Text(subtitle)
                            .font(MercuryType.figureCaption)
                            .foregroundStyle(MercuryColor.inkMuted.color)
                        if isFresh {
                            Text("Rebuilt from your latest mail")
                                .font(MercuryType.figureCaption)
                                .foregroundStyle(MercuryColor.accent.color)
                        }
                        // Muted ink, not the accent and not red. The briefing
                        // shipped and is worth playing (rule 7); this says what
                        // it lacks so nobody waits for a segment that is not
                        // coming, and it is quieter than the play button by
                        // design.
                        if let notice, !isLoading {
                            Label(notice, systemImage: "info.circle")
                                .font(MercuryType.figureCaption)
                                .foregroundStyle(MercuryColor.inkMuted.color)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.top, MercurySpace.hair)
                        }
                    }
                    Spacer(minLength: 0)
                }
                if !chapters.isEmpty {
                    ChapterProgress(chapters: chapters, positionMs: positionMs)
                }
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
        .buttonStyle(.mercuryPress)
        .disabled(isLoading)
        .accessibilityLabel(isPlaying ? "\(title), playing" : "Play \(title.lowercased())")
        .accessibilityValue(isLoading ? subtitle
                            : [subtitle, notice].compactMap { $0 }.joined(separator: ". "))
    }

    private var subtitle: String {
        if isLoading { return "Getting today's briefing…" }
        // No summary means no manifest yet — the honest line is an
        // invitation, not an invented runtime.
        return summary ?? "Tap to play"
    }

    private var isLoading: Bool { state == .loading }

    @ViewBuilder
    private var glyph: some View {
        ZStack {
            // The same filled disc as the player's own play button, so the
            // two read as one control. `inkOnAccent` over the accent is
            // measured in `ContrastTests`.
            Circle().fill(MercuryColor.accent.color)
            if isLoading {
                ProgressView()
                    .tint(MercuryColor.inkOnAccent.color)
            } else {
                Image(systemName: isPlaying ? "pause.fill" : "play.fill")
                    .font(.system(size: 22, weight: .semibold))
                    .foregroundStyle(MercuryColor.inkOnAccent.color)
            }
        }
        .frame(width: 56, height: 56)
        .accessibilityHidden(true)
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

    // MARK: - Layout

    /// The glyph sits beside the text until the type gets large enough that
    /// doing so leaves the text two words wide.
    @ViewBuilder
    private func layout<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        if typeSize.isAccessibilitySize {
            VStack(alignment: .leading, spacing: MercurySpace.snug) { content() }
        } else {
            HStack(spacing: MercurySpace.comfortable) { content() }
        }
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

    private static let gap: CGFloat = 3

    var body: some View {
        let position = positionMs()
        GeometryReader { proxy in
            let widths = BriefingChapters.widths(
                chapters, total: proxy.size.width, gap: Self.gap)
            HStack(spacing: Self.gap) {
                ForEach(Array(chapters.enumerated()), id: \.element.id) { index, chapter in
                    let width = index < widths.count ? widths[index] : 0
                    ZStack(alignment: .leading) {
                        Rectangle().fill(MercuryColor.inkFaint.color.opacity(0.28))
                        Rectangle()
                            .fill(MercuryColor.accent.color)
                            .frame(width: width * chapter.fill(atMs: position))
                    }
                    .frame(width: width)
                    .clipShape(Capsule())
                }
            }
        }
        .frame(height: 5)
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
