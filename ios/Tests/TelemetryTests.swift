import Foundation
import Testing
@testable import TurboTearsCore

private let fixture = """
{
  "session":{"season":2027,"round":2,"event":"GP","kind":"race","label":"Гонка",
             "start":1800000000,"end":1800007200,"confirmed_live":true},
  "status":"live","server_time":1800000020000,"updated":1800000019000,"buffer_ms":7000,
  "track":[[10,15],[20,10],[100,200]],"drivers":[
    {"number":4,"position":1,"code":"NOR","name":"Lando Norris","team":"McLaren","color":"FFA100",
     "path":[[1800000013000,10,20],[1800000013250,40,70],[1800000018000,400,700]],
     "data":[[1800000013000,256,7,10000,92,0,null],[1800000013250,0,0,0,null,100,null]]}
  ]
}
"""

private func frame(_ text: String = fixture) throws -> TelemetryFrame {
    try Weekend.decoder().decode(TelemetryFrame.self, from: Data(text.utf8))
}

@Test func motionUsesRealTimeAndStopsAcrossDataGaps() throws {
    let board = try frame()
    let clock = try #require(board.session)
    let car = try #require(board.checked(for: clock).drivers.first)
    let t = board.playhead(elapsed: 0.125)
    #expect(t == 1800000013125)
    #expect(car.location(at: t) == TrackPoint(x: 25, y: 45))
    #expect(car.location(at: t, smooth: false) == TrackPoint(x: 10, y: 20))
    #expect(car.location(at: t-500) == nil)
    #expect(car.location(at: t+3000) == nil)
    #expect(car.location(at: t+10000) == nil)
    #expect(car.reading(at: t)?.speed == 256)
    #expect(car.reading(at: t+150)?.transmission == "N")
    #expect(car.reading(at: t+150)?.throttle == nil)
    #expect(car.reading(at: t+3000) == nil)
    #expect(board.playhead(elapsed: 30) == board.updated)
    #expect(board.isStale(elapsed: 15))
    #expect(!board.isStale(elapsed: 1))
}

@Test func rejectDifferentStartAndOutOfOrderCarSamples() throws {
    let board = try frame()
    let clock = try #require(board.session)
    let moved = try frame(fixture.replacingOccurrences(of: "1800000000,", with: "1800000050,"))
    #expect(throws: TimingError.self) { try moved.checked(for: clock) }
    let unsorted = try frame(fixture.replacingOccurrences(of: "1800000013250", with: "1800000012750"))
    #expect(throws: TimingError.self) { try unsorted.checked(for: clock) }
}

@Test func routeUsesSharedTrackAliasesAndVerticalAxis() throws {
    #expect(CircuitOutline.key("Monte Carlo") == "monaco")
    #expect(CircuitOutline.key("São Paulo") == "saopaulo")
    #expect(CircuitOutline.key("Abu Dhabi") == "yasmarina")
    #expect(CircuitOutline.key("Yas Island") == "yasmarina")
    #expect(CircuitOutline.key("Montmeló") == "barcelona")
    #expect(CircuitOutline.key("Losail") == "lusail")
    #expect(CircuitOutline.key("Interlagos") == "saopaulo")
    #expect(CircuitOutline.key("Miami Gardens") == "miami")
    let track = CircuitOutline(name: "Example", points: [.init(x: -1, y: 20), .init(x: 5, y: 0)])
    let bounds = try #require(TrackBounds(points: track.route))
    #expect(bounds.center == TrackPoint(x: 2, y: -10))
    #expect(bounds.width == 6 && bounds.height == 20)
    #expect(TrackBounds(points: []) == nil)
}
