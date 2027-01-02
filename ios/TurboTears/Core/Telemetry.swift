import Foundation

struct CircuitOutline: Decodable, Sendable {
    let name: String
    let points: [TrackPoint]

    // Same location keys as TrackViewer on the site.
    static func key(_ location: String) -> String {
        let key = location.lowercased().decomposedStringWithCanonicalMapping
            .replacingOccurrences(of: "[^a-z0-9]", with: "", options: .regularExpression)
        let aliases = ["montecarlo": "monaco", "miamigardens": "miami", "marinabay": "singapore",
                       "abudhabi": "yasmarina", "yasisland": "yasmarina", "kualalumpur": "sepang",
                       "spa": "spafrancorchamps", "catalunya": "barcelona", "montmelo": "barcelona",
                       "losail": "lusail", "interlagos": "saopaulo"]
        return aliases[key] ?? key
    }

    // Site coordinates use screen-down Y, OpenF1 uses Cartesian coordinates.
    var route: [TrackPoint] { points.map { TrackPoint(x: $0.x, y: -$0.y) } }
}

struct TrackPoint: Decodable, Equatable, Sendable {
    let x, y: Double

    init(x: Double, y: Double) { self.x = x; self.y = y }

    init(from decoder: Decoder) throws {
        var values = try decoder.unkeyedContainer()
        try self.init(values: &values)
    }

    init(values: inout UnkeyedDecodingContainer) throws {
        x = try values.decode(Double.self)
        y = try values.decode(Double.self)
        guard abs(x) <= 1_000_000, abs(y) <= 1_000_000 else { throw TimingError.invalid }
    }
}

struct CarLocation: Decodable, Sendable {
    let time: Double
    let point: TrackPoint

    init(from decoder: Decoder) throws {
        var values = try decoder.unkeyedContainer()
        time = try values.decode(Double.self)
        point = try TrackPoint(values: &values)
    }
}

struct CarReading: Decodable, Sendable {
    let time: Double
    let speed, gear, rpm, throttle, brake, drs: Int?

    init(from decoder: Decoder) throws {
        var values = try decoder.unkeyedContainer()
        time = try values.decode(Double.self)
        speed = try values.decodeIfPresent(Int.self)
        gear = try values.decodeIfPresent(Int.self)
        rpm = try values.decodeIfPresent(Int.self)
        throttle = try values.decodeIfPresent(Int.self)
        brake = try values.decodeIfPresent(Int.self)
        drs = try values.decodeIfPresent(Int.self)
    }

    var transmission: String { gear.map { $0 == 0 ? "N" : String($0) } ?? "—" }
    var braking: String { brake.map { $0 > 0 ? "Нажат" : "Отпущен" } ?? "—" }
}

struct TelemetryCar: Decodable, Identifiable, Sendable {
    let number, position: Int
    let name, team, code: String
    let color: String?
    let path: [CarLocation]
    let data: [CarReading]
    var id: Int { number }

    // Only interpolate between real samples. Don't bridge an outage or extrapolate.
    func location(at time: Double, smooth: Bool = true) -> TrackPoint? {
        guard let i = path.lastIndex(where: { $0.time <= time }) else { return nil }
        let a = path[i]
        guard time - a.time <= 1500 else { return nil }
        guard smooth, i + 1 < path.count else { return a.point }
        let b = path[i + 1]
        let gap = b.time - a.time
        guard gap > 0, gap <= 1200 else { return a.point }
        let t = (time - a.time) / gap
        return TrackPoint(x: a.point.x + t * (b.point.x - a.point.x),
                          y: a.point.y + t * (b.point.y - a.point.y))
    }

    func reading(at time: Double) -> CarReading? {
        data.last { $0.time <= time && time - $0.time <= 1500 }
    }
}

struct TelemetryFrame: Decodable, Sendable {
    let session: RaceClock?
    let status: String
    let reason: String?
    let serverTime: Double
    let bufferMs: Double?
    let updated: Double?
    let track: [TrackPoint]
    let drivers: [TelemetryCar]

    func checked(for clock: RaceClock) throws -> Self {
        guard session?.id == clock.id, session?.start == clock.start,
              drivers.count <= 50, track.count <= 2000, Set(drivers.map(\.number)).count == drivers.count,
              drivers.allSatisfy({ car in
                  car.path.count <= 80 && car.data.count <= 80 &&
                  zip(car.path, car.path.dropFirst()).allSatisfy { $0.time < $1.time } &&
                  zip(car.data, car.data.dropFirst()).allSatisfy { $0.time < $1.time }
              }) else { throw TimingError.invalid }
        return self
    }

    // Playback uses provider timestamps in milliseconds. Phone clock skew cancels out.
    func playhead(elapsed: TimeInterval) -> Double {
        guard let updated else { return serverTime }
        guard status == "live" else { return updated }
        return min(updated, serverTime - (bufferMs ?? 6000) + max(0, elapsed) * 1000)
    }

    func isStale(elapsed: TimeInterval) -> Bool {
        status == "stale" || (status == "live" && serverTime + elapsed * 1000 - (updated ?? 0) > 15000)
    }

    var extent: TrackBounds? {
        TrackBounds(points: track.isEmpty ? drivers.flatMap { $0.path.map(\.point) } : track)
    }
}

struct TrackBounds: Sendable {
    let center: TrackPoint
    let width, height: Double

    init?(points: [TrackPoint]) {
        guard let first = points.first else { return nil }
        var left = first.x, right = first.x, bottom = first.y, top = first.y
        for p in points.dropFirst() {
            left = min(left, p.x)
            right = max(right, p.x)
            bottom = min(bottom, p.y)
            top = max(top, p.y)
        }
        center = TrackPoint(x: (left + right) / 2, y: (bottom + top) / 2)
        width = max(1, right - left)
        height = max(1, top - bottom)
    }
}
