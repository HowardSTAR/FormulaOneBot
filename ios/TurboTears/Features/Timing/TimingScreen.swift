import SwiftUI

func fetchTiming<T: Decodable & Sendable>(_ baseURL: URL, path: String) async throws -> T {
    let request = URLRequest(url: baseURL.appending(path: path), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 20)
    let (data, response) = try await URLSession.shared.data(for: request)
    guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw TimingError.invalid }
    return try Weekend.decoder().decode(T.self, from: data)
}

struct TimingRoot: View {
    let baseURL: URL
    @State private var timing = TimingStore()
    @Environment(\.scenePhase) private var phase

    var body: some View {
        TimingScreen(baseURL: baseURL)
            .environment(timing)
            .task(id: phase) {
                if phase == .active { await timing.run(baseURL) }
            }
    }
}

@Observable @MainActor
final class TimingStore {
    private(set) var board: TimingSnapshot?
    private(set) var failed = false
    private(set) var moves: [Int: Int] = [:]
    private var request: UUID?

    func run(_ baseURL: URL) async {
        while !Task.isCancelled {
            await refresh(baseURL)
            do { try await Task.sleep(for: .seconds(failed ? 15 : board?.nextPoll ?? 12)) }
            catch { return }
        }
    }

    func refresh(_ baseURL: URL) async {
        let id = UUID()
        request = id
        do {
            let response: TimingSnapshot = try await fetchTiming(baseURL, path: "api/v1/live-timing")
            guard request == id, !Task.isCancelled else { return }
            let next = try response.validated()
            if let board, board.session?.id == next.session?.id, board.session?.start == next.session?.start {
                if let old = board.updated, let new = next.updated, old > new && next.status == "live" { return }
                if next.drivers != board.drivers {
                    moves = Dictionary(uniqueKeysWithValues: next.drivers.compactMap { row -> (Int, Int)? in
                        guard let old = board.drivers.first(where: { $0.number == row.number }),
                              old.position != row.position else { return nil }
                        return (row.number, old.position - row.position)
                    })
                } else { moves = [:] }
            } else { moves = [:] }
            board = next
            failed = false
        } catch {
            if !Task.isCancelled && request == id { failed = true }
        }
    }
}

struct TimingScreen: View {
    @Environment(TimingStore.self) private var timing
    let baseURL: URL
    @Environment(\.dynamicTypeSize) private var size
    @State private var mode = 0
    @State private var expanded = Set<Int>()

    var body: some View {
        List {
            if timing.failed {
                Section {
                    Label(timing.board == nil ? "Тайминг недоступен" : "Нет связи. Показаны последние данные.",
                          systemImage: "wifi.exclamationmark")
                    Button("Повторить") { Task { await timing.refresh(baseURL) } }.buttonStyle(.glass)
                }
            }
            if let board = timing.board {
                if let clock = board.session {
                    Section {
                        header(board, clock: clock)
                        if board.isCurrent && board.status != "finished" {
                            NavigationLink {
                                TrackScreen(baseURL: baseURL, clock: clock)
                            } label: {
                                Label("Карта и телеметрия", systemImage: "point.topleft.down.to.point.bottomright.curvepath")
                            }
                        }
                    }.listRowBackground(TurboTheme.surface)
                }
                if board.drivers.isEmpty {
                    Section {
                        ContentUnavailableView(emptyTitle(board), systemImage: "stopwatch",
                                               description: Text(emptyNote(board)))
                    }.listRowBackground(Color.clear)
                } else {
                    classification(board)
                }
            } else if !timing.failed { ProgressView("Получаем позиции…") }
        }
        .navigationTitle("Лайв-тайминг").navigationBarTitleDisplayMode(.inline)
        .toolbar(.visible, for: .navigationBar)
        .scrollContentBackground(.hidden).background(TurboTheme.background)
        .refreshable { await timing.refresh(baseURL) }
        .onChange(of: timing.board?.session?.id) { _, _ in mode = 0; expanded.removeAll() }
    }

    private func header(_ board: TimingSnapshot, clock: RaceClock) -> some View {
        VStack(alignment: .leading, spacing: 9) {
            Text(clock.event).font(.title2.bold())
            TimelineView(.periodic(from: .now, by: 5)) { tick in
                let summary = board.summary(favorites: [], now: tick.date)
                VStack(alignment: .leading, spacing: 7) {
                    Label(clock.label + " · " + (timing.failed ? "Нет связи" : summary.title), systemImage: "flag.checkered")
                        .foregroundStyle(TurboTheme.accent).font(.headline)
                    if let updated = board.updated {
                        let time = Date(timeIntervalSince1970: Double(updated))
                        Text("OpenF1 · \(time.formatted(date: .omitted, time: .standard))")
                            .font(.footnote.monospacedDigit()).foregroundStyle(TurboTheme.muted)
                    } else if clock.starts > tick.date {
                        Text(clock.starts, format: .dateTime.weekday(.wide).day().month(.wide).hour().minute())
                            .font(.subheadline.monospacedDigit())
                    }
                }
            }
            if !board.drivers.isEmpty && (board.status == "stale" || board.reason == "access") {
                Text(emptyNote(board)).font(.footnote).foregroundStyle(TurboTheme.muted)
            }
        }.padding(.vertical, 7)
    }

    private func emptyTitle(_ board: TimingSnapshot) -> String {
        switch board.status {
        case "scheduled": "Сессия ещё не началась"
        case "idle": "Сейчас нет заездов"
        case "unavailable": "Нет данных тайминга"
        case "finished": "Сессия завершена"
        default: "Ждём первые позиции"
        }
    }

    private func emptyNote(_ board: TimingSnapshot) -> String {
        if board.reason == "access" { return "Источник пока не даёт доступ к прямой трансляции." }
        if board.status == "idle" { return "Ближайшие старты можно посмотреть в календаре." }
        if board.status == "finished" { return "Официальная классификация появится в результатах этапа." }
        return "Таблица обновится автоматически, когда поступят новые данные."
    }

    private func classification(_ board: TimingSnapshot) -> some View {
        let rows = board.drivers
        let labels = board.racing ? ["Отрыв", "Интервал", "Посл. круг"] : ["Лучший", "Последний"]
        let fastest = board.drivers.compactMap(\.best).min()
        return Section {
            Picker("Данные", selection: $mode) {
                ForEach(labels.indices, id: \.self) { Text(labels[$0]).tag($0) }
            }.pickerStyle(.segmented)
                .listRowBackground(Color.clear).listRowSeparator(.hidden)
            ForEach(rows) { row in
                DisclosureGroup(isExpanded: Binding(get: { expanded.contains(row.number) }, set: { value in
                    if value { expanded.insert(row.number) } else { expanded.remove(row.number) }
                })) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("#\(row.number) · \(row.name)").font(.headline)
                        LabeledContent("Круг", value: row.lap.map(String.init) ?? "—")
                        LabeledContent("Последний", value: TimingDriver.time(row.last))
                        LabeledContent("Лучший", value: TimingDriver.time(row.best))
                        if board.isCurrent, board.status != "finished", let clock = board.session {
                            NavigationLink("На карте · " + row.code) {
                                TrackScreen(baseURL: baseURL, clock: clock, driver: row.number)
                            }
                        }
                        if board.racing {
                            LabeledContent("До лидера", value: row.gap ?? "—")
                            LabeledContent("До машины впереди", value: row.interval ?? "—")
                        }
                    }.font(.subheadline.monospacedDigit()).padding(.vertical, 9)
                } label: {
                    let layout = size.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading)) : AnyLayout(HStackLayout(spacing: 10))
                    layout {
                        HStack(spacing: 8) {
                            Text("\(row.position)").font(.headline.monospacedDigit()).frame(minWidth: 26, alignment: .leading)
                            VStack(alignment: .leading, spacing: 3) {
                                HStack(spacing: 5) {
                                    Text(row.code).font(.headline)
                                    if let change = timing.moves[row.number] {
                                        HStack(spacing: 2) {
                                            Image(systemName: change > 0 ? "arrow.up" : "arrow.down")
                                            Text(String(abs(change)))
                                        }.font(.caption.bold()).accessibilityElement(children: .combine)
                                            .accessibilityLabel(change > 0 ? "Вверх на \(change)" : "Вниз на \(-change)")
                                    }
                                }
                                if !row.team.isEmpty { Text(row.team).font(.caption).foregroundStyle(TurboTheme.muted) }
                            }
                        }
                        if !size.isAccessibilitySize { Spacer(minLength: 0) }
                        VStack(alignment: size.isAccessibilitySize ? .leading : .trailing, spacing: 3) {
                            Text(metric(row, racing: board.racing)).font(.subheadline.monospacedDigit().weight(.semibold))
                            if row.best != nil && row.best == fastest {
                                Text("Быстрый круг").font(.caption2.bold()).foregroundStyle(TurboTheme.accent)
                            }
                        }.layoutPriority(1)
                    }.padding(.vertical, 4)
                }
            }
        } header: {
            Text("Позиции пилотов")
        } footer: {
            Text(board.status == "finished" ? "Предварительный порядок на финише." :
                 "Нажмите на пилота для подробностей. Стрелки показывают изменение места с прошлого обновления.")
        }.listRowBackground(TurboTheme.surface)
    }

    private func metric(_ driver: TimingDriver, racing: Bool) -> String {
        if !racing { return TimingDriver.time(mode == 0 ? driver.best : driver.last) }
        if mode == 2 { return TimingDriver.time(driver.last) }
        if driver.position == 1 { return "Лидер" }
        return (mode == 0 ? driver.gap : driver.interval) ?? "—"
    }
}
