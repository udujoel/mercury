import AVFoundation

/// How loud the briefing is this instant.
///
/// The shapes on screen claim to follow the hosts' voices, so they are driven
/// by the audio rather than by a loop. Written on the queue taps are delivered
/// to, which is not the render thread, and read on the main one. Deliberately
/// not observable: a view that wants it polls it once a frame inside a
/// `TimelineView`, and nothing else is redrawn.
final class VoiceMeter {
    private let lock = NSLock()
    private var target = 0.0
    private var shown = 0.0
    private var lastRead: TimeInterval = 0

    /// The level to draw now, 0 to 1.
    ///
    /// The tap delivers about ten buffers a second whatever size is asked for,
    /// and a shape that moved ten times a second would stutter. So a reading
    /// eases towards the newest buffer, quickly up and slowly down. By elapsed
    /// time rather than by call, because more than one view reads it.
    var level: Double { level(at: ProcessInfo.processInfo.systemUptime) }

    func level(at now: TimeInterval) -> Double {
        lock.lock()
        defer { lock.unlock() }
        let elapsed = min(max(now - lastRead, 0), 1)
        lastRead = now
        let settling = target > shown ? 0.05 : 0.16
        shown += (target - shown) * (1 - exp(-elapsed / settling))
        return shown
    }

    func record(rms: Double) {
        let level = Self.normalised(rms: rms)
        lock.lock()
        target = level
        lock.unlock()
    }

    func reset() {
        lock.lock()
        target = 0
        shown = 0
        lock.unlock()
    }

    /// Quiet speech to loud speech, about -45 to -12 dBFS, as 0 to 1.
    static func normalised(rms: Double) -> Double {
        guard rms > 0 else { return 0 }
        let decibels = 20 * log10(rms)
        return min(max((decibels + 45) / 33, 0), 1)
    }

    /// Starts listening. Call `detach` before attaching to the same node again:
    /// a bus takes one tap, and a second is a crash.
    func attach(to node: AVAudioNode) {
        node.installTap(onBus: 0, bufferSize: 1024, format: nil) { [weak self] buffer, _ in
            guard let samples = buffer.floatChannelData?[0], buffer.frameLength > 0 else { return }
            var sum: Float = 0
            for index in 0..<Int(buffer.frameLength) { sum += samples[index] * samples[index] }
            self?.record(rms: Double((sum / Float(buffer.frameLength)).squareRoot()))
        }
    }

    func detach(from node: AVAudioNode) {
        node.removeTap(onBus: 0)
        reset()
    }
}
