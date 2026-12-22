import SwiftUI

/// The desk, in Particle's shape.
///
/// What this replaces: a horizontal row of 180pt cards. That row said "there
/// is more here" and showed almost none of it — two and a half headlines at a
/// size you had to lean in for, on a screen with a whole column of width
/// going spare.
///
/// Particle's answer, and now this one: most stories are a **thumbnail row** —
/// image left, source count and age above, headline in two or three lines you
/// can actually read. Occasionally one is promoted to a **lead card**: full
/// width, big image, headline over it, a sentence of standfirst.
///
/// The promotion is not decoration. A briefing where every story looks equally
/// important is a feed, and the reason to have a desk rather than a feed is
/// that something is the biggest story of the morning.
struct DeskFeed: View {
    /// EVERY story on the desk, uncapped.
    ///
    /// The cap is applied here rather than by the caller, and that is not a
    /// tidying preference: choosing the lead from an already-truncated list
    /// picks the most-covered story of the first twelve, not of the morning.
    /// A day where coverage concentrates on something that happens to sort
    /// thirteenth would lead with the wrong story and look deliberate.
    let stories: [DigestStory]
    /// How many rows to show beneath the lead. Enough to feel like a desk,
    /// few enough to still be a briefing — this morning's digest holds 174
    /// browsable stories, and rendering them all is the feed Mercury exists
    /// to replace.
    var limit: Int = 12
    let onSelect: (DigestStory) -> Void

    /// The lead is the most-covered story the hosts actually discussed.
    ///
    /// Source count is the honest signal here: it is the number of
    /// publications that independently thought the story worth writing about,
    /// which is exactly what "big" means on a news morning. Falling back to
    /// the first covered story keeps a lead on a quiet day, and nil on a day
    /// with nothing covered means no lead rather than an arbitrary one.
    private var lead: DigestStory? {
        stories.filter(\.coveredInAudio).max { $0.sourceCount < $1.sourceCount }
    }

    private var rest: [DigestStory] {
        let others = lead.map { l in stories.filter { $0.id != l.id } } ?? stories
        return Array(others.prefix(limit))
    }

    var body: some View {
        // LAZY, and this is a real cost rather than a preference.
        //
        // A plain `VStack` builds every row immediately, and each row holds
        // an `AsyncImage` — so opening Home fired thirteen image downloads
        // at once before a single one was on screen. That went unnoticed
        // for as long as the deployed Worker had no `/digest` route and the
        // desk was always empty; the first morning it actually rendered,
        // Home got visibly slower to open.
        //
        // `TranscriptView` deliberately does NOT use this — there a lazy
        // stack measures rows during an animated `scrollTo` and the text
        // shakes. Nothing scrolls this programmatically.
        LazyVStack(alignment: .leading, spacing: 0) {
            // The lead first. It used to sit third, on the reasoning that at
            // the top it would push the play button off the screen, but the
            // play button is above this whole section. Third, the biggest
            // story of the morning was the one you had to scroll to.
            if let lead {
                LeadCard(story: lead) { onSelect(lead) }
                    .padding(.bottom, MercurySpace.snug)
            }

            ForEach(rest) { story in
                DeskRow(story: story) { onSelect(story) }
                    .modifier(GlideIn())
            }
        }
    }
}

/// Rows swell into place as they come up from the foot of the screen.
private struct GlideIn: ViewModifier {
    @Environment(\.mercuryMotion) private var motion

    func body(content: Content) -> some View {
        let moves = motion.allowsAmbientMotion
        return content.scrollTransition(.interactive, axis: .vertical) { row, phase in
            // Only from below. Shrinking a row as it leaves the top takes it
            // away from someone still reading it.
            let arriving = moves && phase == .bottomTrailing
            return row
                .scaleEffect(arriving ? 0.9 : 1, anchor: .top)
                .opacity(arriving ? 0.4 : 1)
        }
    }
}

/// One story as a row: thumbnail, then the reading matter.
struct DeskRow: View {
    @Environment(\.dynamicTypeSize) private var typeSize

    let story: DigestStory
    let onTap: () -> Void

    var body: some View {
        Button(action: onTap) {
            HStack(alignment: .top, spacing: MercurySpace.base) {
                Thumbnail(url: story.imageURL, side: side)

                VStack(alignment: .leading, spacing: MercurySpace.tight) {
                    DeskEyebrow(story: story)

                    Text(story.headline)
                        .font(MercuryType.rowTitle)
                        .foregroundStyle(MercuryColor.ink.color)
                        .multilineTextAlignment(.leading)
                        .lineLimit(3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.vertical, MercurySpace.base)
            .contentShape(Rectangle())
        }
        .buttonStyle(.mercuryPress)
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the story")
    }

    /// Grows with the text, so the thumbnail does not shrink into a stamp
    /// beside a headline set three times its height.
    private var side: CGFloat { typeSize.isAccessibilitySize ? 104 : 80 }
}

/// The morning's biggest story, given the width to say so.
///
/// Two forms. With a photograph, the text sits on a scrim at the foot of it.
/// Without one, which is ordinary because rule 5 discards the email bodies
/// pictures live in, it is a card in the day's colour: white text over a
/// darkened placeholder looked like an image that had failed.
struct LeadCard: View {
    @Environment(\.dayTheme) private var theme

    let story: DigestStory
    let onTap: () -> Void

    /// Black behind the lead's text, at its LIGHTEST point.
    ///
    /// The old scrim was a gradient over the card's lower half, so a long
    /// headline climbed out of it and its eyebrow landed on bare photograph.
    /// This one is sized by the text. `ContrastTests` checks the value
    /// against a pure white picture, the worst a photograph can be.
    nonisolated static let scrimOpacity = 0.62
    nonisolated static let standfirstOpacity = 0.85
    private static let scrimFade: CGFloat = 72

    var body: some View {
        Button(action: onTap) {
            if let url = story.imageURL {
                photograph(url)
            } else {
                text(ink: theme.ink.color)
                    .padding(MercurySpace.generous)
                    .dayCard(theme)
            }
        }
        .buttonStyle(.mercuryPress)
        .accessibilityElement(children: .combine)
        .accessibilityHint("Opens the story")
    }

    private func photograph(_ url: URL) -> some View {
        let shape = RoundedRectangle(cornerRadius: MercuryColor.cardCornerRadius,
                                     style: .continuous)
        return text(ink: .white, standfirst: .white.opacity(Self.standfirstOpacity))
            .padding(MercurySpace.gutter)
            .padding(.top, Self.scrimFade - MercurySpace.gutter)
            .background {
                VStack(spacing: 0) {
                    LinearGradient(colors: [.black.opacity(0), .black.opacity(Self.scrimOpacity)],
                                   startPoint: .top, endPoint: .bottom)
                        .frame(height: Self.scrimFade)
                    LinearGradient(colors: [.black.opacity(Self.scrimOpacity), .black.opacity(0.85)],
                                   startPoint: .top, endPoint: .bottom)
                }
            }
            // MINIMUM height, not fixed, so the card grows at accessibility
            // type sizes instead of clipping its headline.
            .frame(maxWidth: .infinity, minHeight: 360, alignment: .bottomLeading)
            // The picture is a BACKGROUND, not a sibling in a stack. A
            // fill-mode image overflows the size it is offered, and as a
            // sibling it widened the card past the screen and the headline
            // with it. A background never contributes to layout.
            .background { StoryImage(url: url) }
            .clipShape(shape)
            .contentShape(shape)
    }

    private func text(ink: Color, standfirst standfirstInk: Color? = nil) -> some View {
        VStack(alignment: .leading, spacing: MercurySpace.snug) {
            DeskEyebrow(story: story, ink: ink)

            Text(story.headline)
                .font(MercuryType.headline)
                .foregroundStyle(ink)
                .multilineTextAlignment(.leading)
                .lineLimit(3)
                .fixedSize(horizontal: false, vertical: true)

            if let standfirst {
                Text(standfirst)
                    .font(MercuryType.cardBody)
                    .foregroundStyle(standfirstInk ?? ink)
                    .multilineTextAlignment(.leading)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The first bullet, or the paragraph. Bullets are written for the detail
    /// view and the first one is reliably the most important fact, which is
    /// exactly what a standfirst wants.
    private var standfirst: String? {
        story.points.first ?? story.summary
    }
}

/// The outlets' marks, then "Reuters +3 · 2 hours ago", with the waveform when
/// the hosts covered it.
///
/// It said "4 ARTICLES", which counted cluster MEMBERS — a newsletter that
/// wrote about the story twice was two of the four — and a bare count asks
/// to be trusted. Particle puts the publishers on every story in the feed,
/// because who reported something is the first thing you judge it by; this
/// does the same, with the most authoritative outlet named and drawn first.
struct DeskEyebrow: View {
    let story: DigestStory
    /// What to write in on a picture or a coloured card. Nil on paper.
    var ink: Color?

    /// Worked out once per view rather than on every read: `body` and
    /// `line` both need it, and a desk renders a dozen of these.
    private let outlets: [String]

    init(story: DigestStory, ink: Color? = nil) {
        self.story = story
        self.ink = ink
        self.outlets = SourceAttribution.outlets(of: story)
    }

    var body: some View {
        HStack(spacing: MercurySpace.snug) {
            if !outlets.isEmpty {
                SourceStack(outlets: outlets, onDarkGround: ink != nil)
            }
            HStack(spacing: MercurySpace.tight) {
                if story.coveredInAudio {
                    Image(systemName: "waveform")
                        .font(.caption2)
                        .accessibilityLabel("In your briefing")
                }
                // Sentence case. In capitals it ran on every row of the desk
                // and competed with the headline it introduces.
                Text(line)
                    .font(MercuryType.figureCaption)
                    .lineLimit(1)
            }
            Spacer(minLength: 0)
        }
        .foregroundStyle(ink ?? MercuryColor.inkFaint.color)
    }

    private var line: String {
        [SourceAttribution.compact(outlets), StoryDetailView.age(of: story)]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
            .joined(separator: " · ")
    }
}

/// A story's picture, wherever one is drawn.
///
/// Three states, because loading and missing are different facts. The desk
/// drew the sunrise for both, so every picture flashed the mark before it
/// arrived. Now a quiet fill waits and the picture fades in over it, and the
/// mark is left meaning "no photograph".
///
/// Fills whatever it is offered and overflows by design: give it a frame and
/// clip it, or put it in a background or an overlay.
struct StoryImage: View {
    @Environment(\.mercuryMotion) private var motion

    let url: URL?
    /// The mark in the day's full colours, where it is the only picture on
    /// the page. A column of thumbnails in them would shout.
    var isVivid: Bool = false

    var body: some View {
        if let url {
            AsyncImage(
                url: url,
                transaction: Transaction(animation: motion.resolve(MercuryMotion.crossfade))
            ) { phase in
                switch phase {
                case .success(let image):
                    image.resizable().aspectRatio(contentMode: .fill)
                case .empty:
                    MercuryColor.hairline.color
                default:
                    // A publisher's CDN refusing a hotlink is ordinary.
                    MercuryMark(isVivid: isVivid)
                }
            }
        } else {
            MercuryMark(isVivid: isVivid)
        }
    }
}

/// A square picture, clipped.
struct Thumbnail: View {
    let url: URL?
    let side: CGFloat

    var body: some View {
        StoryImage(url: url)
            .frame(width: side, height: side)
            .clipShape(RoundedRectangle(cornerRadius: MercuryColor.thumbnailCornerRadius,
                                        style: .continuous))
            .accessibilityHidden(true)
    }
}

#Preview("Desk") {
    ScrollView {
        DeskFeed(
            stories: [
                DigestStory(id: "a", headline: "Jobs jump pushes Fed hike odds and pulls "
                            + "Bitcoin back below $80,000", sourceCount: 4,
                            sources: [DigestSource(sourceName: "Reuters", title: "t")]),
                DigestStory(id: "b", headline: "Invisible Unicode used to hide phishing "
                            + "keywords, Microsoft warns", sourceCount: 4),
                DigestStory(id: "c",
                            headline: "OpenAI agents hijacked German wiki, researchers say",
                            points: ["Published research links thousands of edits to "
                                     + "Azure and OpenAI-linked infrastructure."],
                            sourceCount: 29, coveredInAudio: true, turnIndex: 3),
                DigestStory(id: "d", headline: "Southeast Asia blockchain funding climbs",
                            sourceCount: 4),
            ],
            onSelect: { _ in }
        )
        .mercuryGutter()
    }
    .background(MercuryColor.surface.color)
}


/// The sunrise, as a view.
///
/// Stands in wherever a story has no picture of its own, which is the
/// ordinary case rather than a failure: rule 5 discards the email bodies
/// that images live in, so a newsletter-only story has nothing to show. A
/// tinted rectangle read as a photograph that had failed to load — this
/// reads as "no photograph", in the same mark as the app icon and the lock
/// screen card.
///
/// Same geometry, but not the icon's fixed colours. Those are paper and
/// burgundy, and in dark mode they put a white tile on the page brighter than
/// every photograph around it.
///
/// Drawn from `MercuryArtwork`'s geometry rather than by loading its bitmap:
/// a thumbnail is 80pt and a lead card is the full width, and rasterising
/// the larger one to fill the smaller wastes memory on every row.
struct MercuryMark: View {
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dayTheme) private var theme

    var isVivid: Bool = false

    /// The icon's sun, held inside the sky it rises into.
    ///
    /// The mark scales by its LONGER side, so on the story page's wide, short
    /// banner the sun was taller than the sky and its top was sliced flat.
    /// Square and tall frames are never near the limit.
    nonisolated static func sunRadius(in size: CGSize) -> CGFloat {
        let sky = size.height * MercuryArtwork.horizonY
        return min(max(size.width, size.height) * MercuryArtwork.sunRadius, sky * 0.8)
    }

    var body: some View {
        // `Canvas`, not stacked shapes with offsets and a mask.
        //
        // The first cut positioned a `Circle` and masked its lower half, and
        // the mask was taller than the circle — so it clipped nothing and
        // every thumbnail showed a full disc floating above the rule rather
        // than a sunrise. Three interacting offsets, none of them wrong on
        // their own.
        //
        // Drawing the clip explicitly removes the arithmetic: the sky is a
        // rectangle, the sun is a circle inside it, and the rule sits on the
        // boundary. It also matches `scripts/make_app_icon.py` line for
        // line, which is the point — this is the same mark.
        Canvas { context, size in
            let side = max(size.width, size.height)
            let horizon = size.height * MercuryArtwork.horizonY
            let radius = Self.sunRadius(in: size)

            // Resolved here rather than left to the token's dynamic colour,
            // so the drawing follows the appearance it is redrawn for.
            let isDark = colorScheme == .dark
            let tint = MercuryColor.accent.resolved(dark: isDark)
            let ground = tint.composited(
                opacity: 0.14, over: MercuryColor.surfaceRaised.resolved(dark: isDark))
            context.fill(Path(CGRect(origin: .zero, size: size)),
                         with: .color(isVivid ? theme.ground.color : ground.color))

            let accent = GraphicsContext.Shading.color(
                isVivid ? theme.sun.color : tint.color)

            // The sun: a disc CLIPPED to the sky, so it reads as rising out
            // of the horizon rather than resting on it.
            context.drawLayer { sky in
                sky.clip(to: Path(CGRect(x: 0, y: 0,
                                         width: size.width, height: horizon)))
                sky.fill(
                    Path(ellipseIn: CGRect(
                        x: size.width / 2 - radius, y: horizon - radius,
                        width: radius * 2, height: radius * 2)),
                    with: accent)
            }

            // The masthead device: a heavy rule and a hairline under it.
            let inset = size.width * MercuryArtwork.ruleInset
            let width = size.width - inset * 2
            context.fill(
                Path(CGRect(x: inset, y: horizon, width: width,
                            height: side * MercuryArtwork.ruleWeight)),
                with: accent)
            context.fill(
                Path(CGRect(
                    x: inset,
                    y: horizon + side * (MercuryArtwork.ruleWeight
                                         + MercuryArtwork.hairlineGap),
                    width: width,
                    height: max(side * MercuryArtwork.hairlineWeight, 0.5))),
                with: accent)
        }
        .accessibilityHidden(true)
    }
}
