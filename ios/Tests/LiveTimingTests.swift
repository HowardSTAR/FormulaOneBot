import Foundation
import Testing
@testable import TurboTearsCore

private let liveJSON = """
{
  "session":{"season":2027,"round":2,"event":"GP","kind":"race","label":"Гонка",
             "start":1800000000,"end":1800007200,"confirmed_live":true},
  "status":"live","lap":14,"flag":"GREEN","updated":1800001200,
  "drivers":[
    {"number":4,"position":1,"code":"NOR","name":"Lando Norris","team":"McLaren","last":89.743,"best":88.005},
    {"number":16,"position":2,"code":"LEC","name":"Charles Leclerc","team":"Ferrari","gap":"+1.201","interval":"+1.201"},
    {"number":81,"position":3,"code":"PIA","name":"Oscar Piastri","team":"McLaren","gap":"+4.272","interval":"+3.071"},
    {"number":44,"position":4,"code":"HAM","name":"Lewis Hamilton","team":"Ferrari","gap":"+1 LAP"}
  ]
}
"""

@Test func timingOrderAndGaps() throws {
    let board = try Weekend.decoder().decode(TimingSnapshot.self, from: Data(liveJSON.utf8)).validated()
    #expect(board.racing && board.lap == 14)
    #expect(board.drivers[2].gap == "+4.272")
    #expect(board.drivers[2].interval == "+3.071")
    #expect(board.drivers[3].gap == "+1 LAP")
    #expect(board.session?.timingLink?.absoluteString == "org.turbotears.ios://timing/2027.2.race")
    #expect(TimingDriver.time(board.drivers[0].last) == "1:29.743")
    #expect(TimingDriver.time(59.9998) == "1:00.000")
    #expect(TimingDriver.time(nil) == "—")
    #expect(TimingDriver.time(.nan) == "—")
}

@Test func activityTracksHighestPlacedFavoriteAndExpires() throws {
    let board = try Weekend.decoder().decode(TimingSnapshot.self, from: Data(liveJSON.utf8)).validated()
    let now = Date(timeIntervalSince1970: 1800001215)
    let timing = board.summary(favorites: ["HAM", "LEC"], now: now)
    #expect(timing.title == "Круг 14")
    #expect(timing.podium == "P1 NOR   P2 LEC   P3 PIA")
    #expect(timing.tracked?.text == "P2 LEC")
    #expect(board.summary(favorites: ["HAM"], now: now).highlight?.text == "P4 HAM")
    #expect(board.summary(favorites: [], now: now).highlight?.text == "P1 NOR")
    #expect(board.summary(favorites: [], now: now.addingTimeInterval(80)).status == "stale")
}

@Test func timingRejectsDuplicateOrReorderedPositions() throws {
    for value in [1, 4, 0] {
        let json = liveJSON.replacingOccurrences(of: "\"position\":2", with: "\"position\":\(value)")
        let board = try Weekend.decoder().decode(TimingSnapshot.self, from: Data(json.utf8))
        #expect(throws: TimingError.self) { try board.validated() }
    }
}

@Test func activityMatchesAppleContentState() throws {
    struct Content: Decodable { let session: RaceClock; let timing: TimingSummary? }
    let payload = """
    {"session":{"season":2027,"round":2,"event":"GP","kind":"race","label":"Гонка",
                "start":1800000000,"end":1800007200,"confirmedLive":true},
     "timing":{"status":"live","lap":27,"updated":1800001200,"flag":"RED",
               "leaders":[{"position":1,"code":"NOR"}],"tracked":{"position":6,"code":"LEC"}}}
    """
    let value = try JSONDecoder().decode(Content.self, from: Data(payload.utf8))
    #expect(value.session.confirmedLive)
    #expect(value.timing?.title == "Красный флаг")
    #expect(value.timing?.highlight?.text == "P6 LEC")
}

@Test func timingWithoutFeedShowsNoInventedStandings() throws {
    let json = #"{"status":"unavailable","reason":"access","session":null,"drivers":[]}"#
    let board = try Weekend.decoder().decode(TimingSnapshot.self, from: Data(json.utf8)).validated()
    #expect(!board.isCurrent)
    #expect(board.nextPoll == 60)
    #expect(board.drivers.isEmpty)
}
