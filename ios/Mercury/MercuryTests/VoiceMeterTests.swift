import XCTest
@testable import Mercury

final class VoiceMeterTests: XCTestCase {

    func testLevelsRunFromQuietSpeechToLoud() {
        XCTAssertEqual(VoiceMeter.normalised(rms: 0), 0)
        XCTAssertEqual(VoiceMeter.normalised(rms: 0.001), 0)
        XCTAssertEqual(VoiceMeter.normalised(rms: 1), 1)
        let middle = VoiceMeter.normalised(rms: 0.05)
        XCTAssertGreaterThan(middle, 0.3)
        XCTAssertLessThan(middle, 0.8)
    }

    /// Up fast, down slowly, and never past what was measured.
    func testAReadingEasesTowardsTheNewestBuffer() {
        let meter = VoiceMeter()
        _ = meter.level(at: 10)
        meter.record(rms: 1)
        let rising = meter.level(at: 10.033)
        XCTAssertGreaterThan(rising, 0.3)
        XCTAssertLessThan(rising, 1)
        XCTAssertEqual(meter.level(at: 11), 1, accuracy: 0.01)

        meter.record(rms: 0)
        let falling = meter.level(at: 11.033)
        XCTAssertGreaterThan(falling, 1 - rising)
        XCTAssertEqual(meter.level(at: 13), 0, accuracy: 0.01)
    }

    /// The sun and the mini player both read it. Twice in one frame must not
    /// move it twice.
    func testReadingTwiceInOneInstantChangesNothing() {
        let meter = VoiceMeter()
        _ = meter.level(at: 10)
        meter.record(rms: 1)
        let first = meter.level(at: 10.033)
        XCTAssertEqual(meter.level(at: 10.033), first)
    }

    func testResetIsSilence() {
        let meter = VoiceMeter()
        meter.record(rms: 1)
        _ = meter.level(at: 10)
        meter.reset()
        XCTAssertEqual(meter.level(at: 11), 0)
    }
}
