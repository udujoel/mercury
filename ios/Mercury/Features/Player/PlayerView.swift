import SwiftUI

/// The player: the two hosts on a stage in the day's colour, and a sheet of
/// paper in front of it with what they are saying.
///
/// The stage is the only decoration. It used to be a wash of colour behind
/// everything, with a caption, a ribbon of chapters and a privacy note stacked
/// round the controls; the caption and the ribbon are one title now, which is
/// also the menu of chapters, and the note is on Show notes.
struct PlayerView: View {
    @Environment(AppState.self) private var appState
    @Environment(\.dynamicTypeSize) private var typeSize
    @Environment(\.dayTheme) private var theme

    private static let sheetCorner: CGFloat = 36

    var body: some View {
        let playback = appState.playback
        let manifest = appState.manifest

        GeometryReader { proxy in
            VStack(spacing: 0) {
                HostsStage(
                    theme: theme,
                    speaking: TranscriptScript.hostIndex(
                        of: playback.currentTurn, in: manifest?.renderedTurns ?? []),
                    isPlaying: playback.isPlaying,
                    level: { [voice = playback.voice] in voice.level }
                )
                .frame(height: stageHeight(in: proxy.size.height))
                .mercuryGutter()

                sheet
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background {
                        UnevenRoundedRectangle(topLeadingRadius: Self.sheetCorner,
                                               topTrailingRadius: Self.sheetCorner,
                                               style: .continuous)
                            .fill(MercuryColor.surface.color)
                            .ignoresSafeArea(edges: .bottom)
                    }
            }
        }
        .background(theme.ground.color.ignoresSafeArea())
        // The stage runs up behind the bar, so the bar has no colour of its
        // own: with one, it changed a frame before the card grew. Its text
        // follows the stage rather than the phone's appearance.
        .toolbarBackground(.hidden, for: .navigationBar)
        .toolbarColorScheme(theme.chrome, for: .navigationBar)
        .background { if theme.chrome == .light { DarkStatusBar().accessibilityHidden(true) } }
        // Only while it plays: a chapter that changes because you chose it is
        // answered by the sound.
        .sensoryFeedback(trigger: playback.currentSegment?.id) { old, _ in
            playback.isPlaying && old != nil ? .impact(flexibility: .soft) : nil
        }
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .principal) { masthead }
            if let manifest, !manifest.sources.isEmpty {
                ToolbarItem(placement: .topBarTrailing) {
                    NavigationLink {
                        ShowNotesView(manifest: manifest,
                                      onSeek: { ms in
                                          Task { await appState.play(fromMs: ms) }
                                      })
                    } label: {
                        Image(systemName: "list.bullet.rectangle")
                            .foregroundStyle(theme.ink.color)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("Show notes")
                    .accessibilityHint("Lists every source this briefing used")
                    // Every entry deep-links into the audio, so it carries
                    // the same hazard as the chapter menu: with nothing
                    // loaded, an offset from a restored briefing would be
                    // applied to today's.
                    .disabled(!appState.isPlaybackCurrent)
                }
            }
        }
    }

    /// Smaller where the words need the room.
    private func stageHeight(in height: CGFloat) -> CGFloat {
        if typeSize.isAccessibilitySize { return height < 640 ? 0 : 84 }
        return min(max(height * 0.24, 96), 200)
    }

    private var sheet: some View {
        let playback = appState.playback
        let manifest = appState.manifest
        let segments = manifest?.segments ?? []

        return VStack(spacing: 0) {
            ChapterMenu(
                segments: segments,
                // Before anything has played, the first one rather than a
                // gap where the title will be.
                activeID: playback.currentSegment?.id ?? segments.first?.id,
                isEnabled: appState.isPlaybackCurrent,
                // Plays rather than merely seeking: choosing a chapter is a
                // request to hear that chapter.
                onSelect: { segment in
                    Task { await appState.play(fromMs: segment.startMs) }
                }
            )
            // Its inputs change a few times in a briefing and this body runs
            // twenty times a second. Rebuilt that often, an open menu
            // flickers.
            .equatable()
            .mercuryGutter()
            .padding(.top, MercurySpace.gutter)

            TranscriptView(
                // `renderedTurns`, not `turns`. A turn whose TTS failed keeps
                // sentinel timings and is excluded from the audio, so showing
                // it puts a line in the script that is never spoken — and
                // tapping it seeks to -1, which starts the briefing over.
                turns: manifest?.renderedTurns ?? [],
                activeTurn: playback.currentTurn,
                isFinished: playback.hasFinished,
                positionMs: playback.positionMs,
                isEnabled: appState.isPlaybackCurrent,
                onSelect: { turn in
                    Task { await appState.play(fromMs: turn.startMs) }
                }
            )
            .frame(maxHeight: .infinity)
            .clipped()
            // The script fades out at both ends. It used to be cut through
            // the middle of a line, directly against what is below it.
            .mask {
                VStack(spacing: 0) {
                    LinearGradient(colors: [.clear, .black], startPoint: .top, endPoint: .bottom)
                        .frame(height: MercurySpace.generous)
                    Rectangle().fill(.black)
                    LinearGradient(colors: [.black, .clear], startPoint: .top, endPoint: .bottom)
                        .frame(height: MercurySpace.major)
                }
            }
            .padding(.top, MercurySpace.base)

            VStack(spacing: MercurySpace.snug) {
                ScrubBar(
                    positionMs: playback.positionMs,
                    durationMs: manifest?.durationMs ?? 0,
                    chapterStartsMs: segments.map(\.startMs),
                    isEnabled: appState.isPlaybackCurrent,
                    onSeek: { appState.seek(toMs: $0) }
                )

                TransportControls(
                    isPlaying: playback.isPlaying,
                    rate: playback.rate,
                    isEnabled: appState.isPlaybackCurrent,
                    onTogglePlay: togglePlay,
                    onSkip: { delta in
                        appState.seek(toMs: PlayerTransport.skipTarget(
                            positionMs: playback.positionMs,
                            byMs: delta,
                            durationMs: manifest?.durationMs ?? 0
                        ))
                    },
                    onCycleRate: { playback.cycleRate() }
                )
            }
            .mercuryGutter()
            .padding(.bottom, MercurySpace.base)
        }
    }

    /// Play, pause, or *fetch first* — because there is a state where the
    /// player is on screen with a manifest and no audio.
    ///
    /// `AppState.restoreLastBriefing()` runs at launch and sets `manifest`
    /// from SwiftData without touching the coordinator, so the mini-player
    /// appears (correctly — there is something to return to) and taps through
    /// to a player whose transcript renders and whose play button did
    /// nothing: `PlaybackCoordinator.play()` opens with `guard file != nil
    /// else { return }`. That is exactly the dead control this task deletes
    /// from the transport row, arriving through a different door.
    ///
    /// `loadState == .ready` is the available signal for "a briefing is in
    /// the engine" — every path that reaches `playback.load(…)` sets it, and
    /// nothing else does. It is a proxy, and the honest fix is a `isLoaded`
    /// on the coordinator, which lives in `Core/` and is not this task's to
    /// add. Flagged in the report.
    /// The same one place Home's card goes through — see
    /// `AppState.togglePlayback`.
    private func togglePlay() {
        Task { await appState.togglePlayback() }
    }

    /// "BRIEFING · 4 SEP".
    ///
    /// From `generatedAt`, not from `briefingId`. The id is a date string the
    /// backend derives in the SERVER's timezone (see `BriefingClock`), so
    /// printing it raw shows a reader in another zone a date that is not
    /// theirs and is not formatted for their locale either.
    private var masthead: some View {
        Text(appState.manifest.map {
            "Briefing · \($0.generatedAt.formatted(.dateTime.day().month(.abbreviated)))"
        } ?? "Briefing")
            .font(MercuryType.chapterTab)
            .foregroundStyle(theme.ink.color)
    }

    // No Share button, deliberately. The only thing there is to share is
    // `manifest.audioUrl`: six minutes of two hosts reading this user's
    // calendar and inbox aloud, at a URL that is a plain object in R2. PRD
    // rule 5 exists because the contents are exactly this sensitive. Sharing a
    // briefing needs an expiring link before it needs a button.
}

/// What is being discussed, large, and the menu of everything else.
///
/// The title says where you are and tapping it says where you can go, which is
/// two controls fewer than a caption and a ribbon of chapters.
struct ChapterMenu: View, Equatable {
    let segments: [BriefingSegment]
    let activeID: String?
    /// False until there is audio in the engine: choosing a chapter is a seek,
    /// and a seek with no file does nothing.
    let isEnabled: Bool
    let onSelect: (BriefingSegment) -> Void

    /// Everything but the closure, which is new on every pass and always does
    /// the same thing.
    nonisolated static func == (lhs: ChapterMenu, rhs: ChapterMenu) -> Bool {
        lhs.segments.map(\.id) == rhs.segments.map(\.id)
            && lhs.segments.map(\.startMs) == rhs.segments.map(\.startMs)
            && lhs.activeID == rhs.activeID
            && lhs.isEnabled == rhs.isEnabled
    }

    private var active: BriefingSegment? { segments.first { $0.id == activeID } }

    var body: some View {
        if let active {
            Menu {
                ForEach(segments) { segment in
                    Button { onSelect(segment) } label: {
                        if segment.id == activeID {
                            Label(segment.label, systemImage: "checkmark")
                        } else {
                            Text(segment.label)
                        }
                    }
                }
            } label: {
                VStack(alignment: .leading, spacing: MercurySpace.hair) {
                    if let part {
                        HStack(spacing: MercurySpace.tight) {
                            Text(part)
                            Image(systemName: "chevron.down").imageScale(.small)
                        }
                        .font(MercuryType.chapterTab)
                        .foregroundStyle(MercuryColor.inkMuted.color)
                    }
                    Text(active.label)
                        .font(MercuryType.greeting)
                        .foregroundStyle(MercuryColor.ink.color)
                        .multilineTextAlignment(.leading)
                        .lineLimit(2)
                        .minimumScaleFactor(0.7)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!isEnabled)
            .accessibilityLabel([active.label, part].compactMap { $0 }.joined(separator: ", "))
            .accessibilityHint("Shows every part of the briefing")
        }
    }

    private var part: String? {
        TranscriptScript.position(ofSegment: activeID, in: segments)
            .map { "Part \($0.index) of \($0.total)" }
    }
}

#Preview {
    NavigationStack {
        PlayerView()
            .environment(AppState())
    }
}

/// Dark status bar text while this is on screen, in dark mode too.
///
/// UIKit asks the navigation controller, SwiftUI's always answers "default",
/// and the screen inside is never asked. A window of its own is asked, so this
/// puts an empty one, which takes no touches, over the app. Without it the
/// clock is white on Friday's coral and Saturday's orange.
private struct DarkStatusBar: UIViewControllerRepresentable {
    func makeUIViewController(context: Context) -> Anchor { Anchor() }
    func updateUIViewController(_ controller: Anchor, context: Context) {}

    final class Anchor: UIViewController {
        private var overlay: UIWindow?

        override func viewIsAppearing(_ animated: Bool) {
            super.viewIsAppearing(animated)
            guard overlay == nil, let scene = view.window?.windowScene else { return }
            let window = Untouchable(windowScene: scene)
            window.rootViewController = DarkContent()
            window.windowLevel = .normal + 1
            window.accessibilityElementsHidden = true
            window.isHidden = false
            overlay = window
        }

        override func viewWillDisappear(_ animated: Bool) {
            super.viewWillDisappear(animated)
            overlay?.isHidden = true
            overlay = nil
        }
    }

    private final class DarkContent: UIViewController {
        override var preferredStatusBarStyle: UIStatusBarStyle { .darkContent }
    }

    private final class Untouchable: UIWindow {
        override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? { nil }
    }
}
