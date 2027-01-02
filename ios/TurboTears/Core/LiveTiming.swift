import Foundation

struct TimingSnapshot: Decodable, Equatable, Sendable {
    let session: RaceClock?
    let status: String
    let reason: String?
    let lap, updated: Int?
    let flag: String?
    let drivers: [TimingDriver]

    var nextPoll: TimeInterval {
        if status == "scheduled", let session {
            return min(60, max(2, session.starts.timeIntervalSinceNow))
        }
        return ["idle", "finished"].contains(status) || reason == "access" ? 60 : 12
    }

    var racing: Bool { session?.kind == "race" || session?.kind == "sprint" }

    var isCurrent: Bool {
        guard let session, session.ends > Date.now else { return false }
        return session.starts <= Date.now || session.confirmedLive
    }

    func status(at date: Date) -> String {
        if status == "live", let updated, date.timeIntervalSince1970 - Double(updated) > 90 { return "stale" }
        return status
    }

    func summary(favorites: [String], now: Date) -> TimingSummary {
        let tracked = drivers.first { favorites.contains($0.code) }
        return TimingSummary(status: status(at: now), lap: lap, updated: updated, flag: flag,
                             leaders: drivers.filter { $0.position <= 3 }.map(\.place), tracked: tracked?.place)
    }

    func validated() throws -> Self {
        guard Set(drivers.map(\.number)).count == drivers.count,
              Set(drivers.map(\.position)).count == drivers.count,
              drivers.map(\.position) == drivers.map(\.position).sorted(),
              drivers.allSatisfy({ (1...50).contains($0.position) && $0.number > 0 }),
              status != "live" || (session != nil && updated != nil && !drivers.isEmpty),
              session.map({ $0.start < $0.end && $0.bit > 0 && $0.round > 0 }) ?? drivers.isEmpty
        else { throw TimingError.invalid }
        return self
    }
}

enum TimingError: Error { case invalid }

struct TimingDriver: Decodable, Equatable, Identifiable, Sendable {
    let number, position: Int
    let code, name, team: String
    let lap: Int?
    let gap, interval: String?
    let last, best: Double?
    var id: Int { number }
    var place: TimingSummary.Place { .init(code: code, position: position) }

    static func time(_ seconds: Double?) -> String {
        guard let seconds, seconds.isFinite, seconds > 0, seconds < 86400 else { return "—" }
        let ms = Int((seconds * 1000).rounded())
        return String(format: "%d:%02d.%03d", ms / 60000, ms / 1000 % 60, ms % 1000)
    }
}

// Also decoded by the widget extension from APNs using default Codable keys.
struct TimingSummary: Codable, Hashable, Sendable {
    struct Place: Codable, Hashable, Sendable {
        let code: String
        let position: Int
        var text: String { "P\(position) \(code)" }
    }
    let status: String
    let lap, updated: Int?
    let flag: String?
    let leaders: [Place]
    let tracked: Place?

    var highlight: Place? { tracked ?? leaders.first }
    var title: String {
        switch status {
        case "finished": return "Финиш"
        case "ended": return "Сессия закрыта"
        case "stale": return "Данные устарели"
        case "waiting": return "Ждём данные"
        case "scheduled": return "До старта"
        case "live":
            if flag == "RED" { return "Красный флаг" }
            if flag == "YELLOW" || flag == "DOUBLE YELLOW" { return "Жёлтый флаг" }
            return lap.map { "Круг \($0)" } ?? "На трассе"
        default: return "Нет данных"
        }
    }
    var podium: String { leaders.map(\.text).joined(separator: "   ") }
}
