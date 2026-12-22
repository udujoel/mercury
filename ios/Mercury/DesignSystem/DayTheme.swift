import SwiftUI

/// The day's colours at full strength.
///
/// `DawnPalette` solves a quiet accent that can be small text on paper. That
/// is the wrong tool for a large surface: at the luminance text needs, orange
/// is brown. These are the same seven hues chosen as grounds, each with an ink
/// that is measured against it in `ContrastTests`, and a sun to put on it.
///
/// The same in light and dark. Dimmed for the night, the warm half of the week
/// turned to mud, and these are cards and a header rather than whole screens.
struct DayTheme: Equatable {
    let ground: RGB
    /// Text and marks on `ground`.
    let ink: RGB
    /// The disc, and the first host.
    let sun: RGB
    /// Glyphs on `sun`.
    let glyph: RGB
    /// The same hue where it has to be small text or a small mark on paper.
    let accent: AdaptiveColor

    static func == (lhs: DayTheme, rhs: DayTheme) -> Bool { lhs.ground == rhs.ground }

    private init(_ weekday: Int, ground: String, ink: String, sun: String) {
        self.ground = RGB(hex: ground)
        self.ink = RGB(hex: ink)
        self.sun = RGB(hex: sun)
        self.glyph = Self.night
        self.accent = DawnPalette.accent(weekday: weekday)
    }

    private static let night = RGB(hex: "191A1F")

    /// Whether the system's own chrome over `ground` should be the light kind.
    var chrome: ColorScheme { ink == Self.night ? .light : .dark }

    /// 1 = Sunday, as in `Calendar.Component.weekday`.
    private static let week: [DayTheme] = [
        DayTheme(1, ground: "FFB300", ink: "191A1F", sun: "FFF4D6"),
        DayTheme(2, ground: "2F5BFF", ink: "FFFFFF", sun: "FFCB3D"),
        DayTheme(3, ground: "6246F5", ink: "FFFFFF", sun: "FFCB3D"),
        DayTheme(4, ground: "9A33E6", ink: "FFFFFF", sun: "FFCB3D"),
        DayTheme(5, ground: "D41C8C", ink: "FFFFFF", sun: "FFCB3D"),
        DayTheme(6, ground: "FF6370", ink: "191A1F", sun: "FFF4D6"),
        DayTheme(7, ground: "FF7A1A", ink: "191A1F", sun: "FFF4D6"),
    ]

    static func theme(weekday: Int) -> DayTheme {
        week.indices.contains(weekday - 1) ? week[weekday - 1] : week[1]
    }

    static func theme(for date: Date, calendar: Calendar = .current) -> DayTheme {
        theme(weekday: calendar.component(.weekday, from: date))
    }

    /// The colours of the day a briefing is FOR.
    ///
    /// From the id rather than from `generatedAt`, for the reason
    /// `BriefingDigest.title` gives: a briefing is often made the evening
    /// before. The calendar strip colours its days by the same ids, so the
    /// chosen day and the card below it cannot disagree.
    static func theme(briefingId: String?, now: Date = .now) -> DayTheme {
        guard let briefingId, let weekday = weekday(of: BriefingID.day(of: briefingId))
        else { return theme(for: now) }
        return theme(weekday: weekday)
    }

    private static func weekday(of day: String) -> Int? {
        let parts = day.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        let components = DateComponents(year: parts[0], month: parts[1], day: parts[2])
        return calendar.date(from: components)
            .map { calendar.component(.weekday, from: $0) }
    }
}

private struct DayThemeKey: EnvironmentKey {
    static var defaultValue: DayTheme { .theme(for: .now) }
}

extension EnvironmentValues {
    /// The colours of the briefing on screen. Set once, by Home.
    var dayTheme: DayTheme {
        get { self[DayThemeKey.self] }
        set { self[DayThemeKey.self] = newValue }
    }
}

extension View {
    /// A card in the day's full colour. One or two to a screen.
    func dayCard(_ theme: DayTheme) -> some View {
        let shape = RoundedRectangle(cornerRadius: MercuryColor.cardCornerRadius,
                                     style: .continuous)
        return background(theme.ground.color, in: shape)
            .clipShape(shape)
            .contentShape(shape)
    }
}
