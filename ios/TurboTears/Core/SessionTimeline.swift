import Foundation

struct RaceClock: Codable, Hashable, Identifiable, Sendable {
    let season, round: Int
    let event, kind, label: String
    let start, end: Int
    let confirmedLive: Bool

    var id: String { "\(season).\(round).\(kind)" }
    var starts: Date { Date(timeIntervalSince1970: Double(start)) }
    var ends: Date { Date(timeIntervalSince1970: Double(end)) }
    var activityStart: Date { starts.addingTimeInterval(-600) }
    var link: URL? { URL(string: "org.turbotears.ios://sessions/\(id)") }
    var timingLink: URL? { round > 0 ? URL(string: "org.turbotears.ios://timing/\(id)") : link }
    var bit: Int {
        switch kind {
        case "practice1", "practice2", "practice3": 1
        case "quali": 2
        case "race": 4
        case "sprint_quali": 8
        case "sprint": 16
        default: 0
        }
    }

    func status(at date: Date) -> String {
        if date >= ends { return "Проверьте итоги" }
        if confirmedLive { return "Идёт сессия" }
        return date < starts ? "До старта" : "По расписанию"
    }
}

struct SessionTimeline: Codable, Equatable, Sendable {
    let available: Bool
    let sessions: [RaceClock]

    func remaining(at date: Date) -> [RaceClock] {
        sessions.filter { $0.ends > date && $0.start < $0.end }.sorted { $0.start < $1.start }
    }

    func transitions(after now: Date) -> [Date] {
        let dates = remaining(at: now).prefix(8).flatMap { [$0.starts, $0.ends] }
        return Set(dates.filter { $0 > now }).sorted()
    }

    static let path = "api/v1/session-timeline"
}
