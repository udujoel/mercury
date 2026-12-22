import SwiftUI

/// The progress line and the two timecodes.
///
/// The player had none of this: no elapsed, no duration, no way to move. Every
/// number here comes from data the app already held — `positionMs` off the
/// coordinator, `durationMs` off the manifest — so this is a control that was
/// missing rather than a capability that was.
struct ScrubBar: View {
    @Environment(\.mercuryMotion) private var motion

    let positionMs: Int
    let durationMs: Int
    /// Where each chapter begins, marked as a gap in the bar.
    var chapterStartsMs: [Int] = []
    /// False until there is audio in the engine. Defaulted so the preview and
    /// every existing call site keep working unchanged.
    var isEnabled: Bool = true
    let onSeek: (Int) -> Void

    /// Non-nil while a finger is down. The coordinator publishes a new
    /// position twenty times a second, so without a local override the line
    /// snaps back under the finger between drag events and the handle
    /// stutters. Committed on release.
    @State private var draggingMs: Int?

    private var shownMs: Int { draggingMs ?? positionMs }

    private var progress: Double {
        PlayerTransport.progress(positionMs: shownMs, durationMs: durationMs)
    }

    /// The chapter under the finger, for the click as it crosses into another.
    private var draggedChapter: Int? {
        draggingMs.map { ms in chapterStartsMs.filter { $0 <= ms }.count }
    }

    var body: some View {
        VStack(spacing: 0) {
            track
            timecodes
        }
        .sensoryFeedback(trigger: draggedChapter) { old, new in
            old != nil && new != nil ? .selection : nil
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Playback position")
        .accessibilityValue(
            PlayerTransport.progressAccessibilityValue(positionMs: positionMs,
                                                       durationMs: durationMs)
        )
        // Swipe up/down on the scrubber moves by the same 15 seconds the skip
        // buttons do, so a VoiceOver user has a way to move through the
        // briefing that does not require hitting an 8pt line.
        .accessibilityAdjustableAction { direction in
            let delta = direction == .increment
                ? PlayerTransport.skipInterval
                : -PlayerTransport.skipInterval
            onSeek(PlayerTransport.skipTarget(positionMs: positionMs,
                                              byMs: delta,
                                              durationMs: durationMs))
        }
    }

    private var track: some View {
        GeometryReader { proxy in
            let width = proxy.size.width
            // One solid bar that thickens under the finger, with no handle.
            // The handle was 10pt on a 2pt line, and a finger covers it.
            let thickness: CGFloat = draggingMs == nil ? 8 : 16
            ZStack(alignment: .leading) {
                Rectangle()
                    .fill(MercuryColor.inkFaint.color.opacity(0.28))
                Rectangle()
                    .fill(MercuryColor.ink.color)
                    .frame(width: max(width * progress, 0))
                ForEach(chapterStartsMs.filter { $0 > 0 && $0 < durationMs }, id: \.self) { ms in
                    Rectangle()
                        .fill(MercuryColor.surface.color)
                        .frame(width: 3)
                        .offset(x: width * PlayerTransport.progress(
                            positionMs: ms, durationMs: durationMs) - 1.5)
                }
            }
            .frame(height: thickness)
            .clipShape(Capsule())
            // Not `resolve`: its substitute is a fade, and there is nothing
            // here to fade, so under Reduce Motion it would still have
            // animated the bar growing.
            .animation(motion.reduceMotion ? nil : MercuryMotion.tap, value: draggingMs == nil)
            .frame(height: proxy.size.height, alignment: .center)
            .contentShape(Rectangle())
            .gesture(
                // `minimumDistance: 0` so a tap anywhere on the line seeks
                // there, which is what an 8pt target needs to be usable at all.
                DragGesture(minimumDistance: 0)
                    .onChanged { value in
                        draggingMs = PlayerTransport.seekTarget(
                            atX: value.location.x, trackWidth: width, durationMs: durationMs)
                    }
                    .onEnded { value in
                        let target = PlayerTransport.seekTarget(
                            atX: value.location.x, trackWidth: width, durationMs: durationMs)
                        draggingMs = nil
                        onSeek(target)
                    }
            )
            // A drag on a coordinator with no file schedules nothing and
            // reports nothing, so on the restore path — a manifest decoded
            // from disk, no audio loaded — the scrubber moved under the
            // finger and sprang back. Disabled says that; a live-looking
            // control that ignores you does not. It is not wired to fetch:
            // dragging a scrubber is not a request to download a briefing.
            .disabled(!isEnabled)
            .opacity(isEnabled ? 1 : 0.4)
        }
        // The line is 8pt; the gesture area is 44. A hairline you cannot hit
        // is decoration.
        .frame(height: 44)
    }

    private var timecodes: some View {
        HStack {
            Text(PlayerTransport.elapsedLabel(positionMs: shownMs, durationMs: durationMs))
            Spacer()
            Text(PlayerTransport.remainingLabel(positionMs: shownMs, durationMs: durationMs))
        }
        // Tabular figures: without them the digits shift sideways as the
        // seconds tick, next to a line that is itself moving.
        .font(MercuryType.timecode)
        .foregroundStyle(MercuryColor.inkMuted.color)
    }
}

#Preview {
    ScrubBar(positionMs: 134_000, durationMs: 360_000,
             chapterStartsMs: [0, 20_000, 60_000, 150_000], onSeek: { _ in })
        .padding()
        .background(MercuryColor.surface.color)
}
