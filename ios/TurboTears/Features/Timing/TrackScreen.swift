import SwiftUI

struct TrackScreen: View {
    let clock: RaceClock
    @Environment(TimingStore.self) private var timing
    let baseURL: URL
    @Environment(\.scenePhase) private var phase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var frame: TelemetryFrame?
    @State private var bounds: TrackBounds?
    @State private var received = Date.now
    @State private var pausedAt: Date?
    @State private var failed = false
    @State private var selected: Int?
    @State private var retry = 0

    init(baseURL: URL, clock: RaceClock, driver: Int? = nil) {
        self.baseURL = baseURL
        self.clock = clock
        _selected = State(initialValue: driver)
    }

    private var ended: Bool {
        guard let board = timing.board else { return clock.ends <= .now }
        return board.session?.id != clock.id || board.session?.start != clock.start || board.status == "finished"
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if ended {
                    ContentUnavailableView("Трансляция завершена", systemImage: "flag.checkered",
                        description: Text("Вернитесь в тайминг, чтобы проверить текущую сессию."))
                } else if let frame, frame.updated ?? 0 > 0, let car = frame.drivers.first(where: { $0.id == selected }) ?? frame.drivers.first {
                    live(frame, car)
                } else if frame != nil || failed {
                    let denied = frame?.reason == "access"
                    ContentUnavailableView(denied ? "Нет доступа к трансляции" : failed ? "Нет связи" : "Ждём телеметрию",
                        systemImage: "point.topleft.down.to.point.bottomright.curvepath",
                        description: Text(denied ? "Источник пока не даёт доступ к данным заезда." :
                            "Карта появится, когда OpenF1 передаст координаты болидов."))
                    Button("Обновить") { retry += 1 }.buttonStyle(.glass).frame(maxWidth: .infinity, minHeight: 44)
                } else {
                    ProgressView("Получаем координаты…").frame(maxWidth: .infinity, minHeight: 200)
                }
            }.padding()
        }
        .background(TurboTheme.background)
        .navigationTitle("Карта и телеметрия").navigationBarTitleDisplayMode(.inline)
        .toolbar(.hidden, for: .tabBar)
        .toolbar {
            if !ended, frame?.updated ?? 0 > 0 {
                Button(pausedAt == nil ? "Пауза" : "Продолжить", systemImage: pausedAt == nil ? "pause.fill" : "play.fill") {
                    pausedAt = pausedAt == nil ? Date.now : nil
                }
            }
        }
        .task(id: "\(phase)-\(pausedAt != nil)-\(retry)-\(ended)") {
            guard phase == .active, pausedAt == nil, !ended else { return }
            await stream()
        }
    }

    @MainActor private func stream() async {
        while !Task.isCancelled {
            let start = Date.now
            do {
                let response: TelemetryFrame = try await fetchTiming(baseURL, path: "api/v1/live-telemetry")
                let next = try response.checked(for: clock)
                guard !Task.isCancelled else { return }
                if selected == nil || !next.drivers.contains(where: { $0.id == selected }) {
                    selected = next.drivers.first?.id
                }
                received = .now
                bounds = next.extent
                frame = next
                failed = false
            } catch {
                if Task.isCancelled { return }
                failed = true
            }
            let denied = frame?.reason == "access" && frame?.status != "live"
            let delay: TimeInterval = failed ? 5 : denied ? 60 : 3
            do { try await Task.sleep(for: .seconds(max(0.5, delay + start.timeIntervalSinceNow))) }
            catch { return }
        }
    }

    @ViewBuilder private func live(_ frame: TelemetryFrame, _ car: TelemetryCar) -> some View {
        TimelineView(.periodic(from: received, by: 1)) { tick in
            let elapsed = (pausedAt ?? tick.date).timeIntervalSince(received)
            let stale = failed || frame.isStale(elapsed: elapsed)
            let at = Date(timeIntervalSince1970: frame.playhead(elapsed: elapsed) / 1000)
            VStack(alignment: .leading, spacing: 5) {
                Text(clock.event).font(.title2.bold())
                HStack {
                    Text(pausedAt != nil ? "Пауза" : stale ? "Данные устарели" : clock.label)
                        .foregroundStyle(TurboTheme.accent).bold()
                    Spacer()
                    Text("OpenF1 · \(at.formatted(date: .omitted, time: .standard))").foregroundStyle(TurboTheme.muted)
                }.font(.subheadline.monospacedDigit())
            }
        }
        if let bounds {
            TimelineView(.animation(minimumInterval: reduceMotion ? 0.5 : 1/30, paused: pausedAt != nil)) { tick in
                let time = frame.playhead(elapsed: (pausedAt ?? tick.date).timeIntervalSince(received))
                CircuitCanvas(track: frame.track, drivers: frame.drivers, bounds: bounds, time: time, selected: car.id) { selected = $0 }
            }
            if frame.track.isEmpty {
                Text("Пока видны только траектории. Для контура нужен полный круг.")
                    .font(.footnote).foregroundStyle(TurboTheme.muted)
            }
        } else {
            Label("Ждём координаты болидов", systemImage: "location.slash").foregroundStyle(TurboTheme.muted)
        }
        VStack(alignment: .leading, spacing: 13) {
            Menu {
                Picker("Пилот", selection: Binding(get: { car.id }, set: { selected = $0 })) {
                    ForEach(frame.drivers) { item in
                        Text("P\(item.position) · \(item.code) · \(item.name)").tag(item.id)
                    }
                }
            } label: {
                HStack(spacing: 12) {
                    Capsule().fill(car.livery).frame(width: 5, height: 38)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(car.name).font(.headline).foregroundStyle(TurboTheme.ink)
                        Text("P\(car.position) · \(car.code) · \(car.team)").font(.subheadline).foregroundStyle(TurboTheme.muted)
                    }
                    Spacer()
                    Image(systemName: "chevron.up.chevron.down").foregroundStyle(TurboTheme.accent)
                }.frame(minHeight: 44).contentShape(Rectangle())
            }.buttonStyle(.glass).buttonBorderShape(.roundedRectangle(radius: 16))
            .accessibilityLabel("Выбрать пилота").accessibilityValue(car.name)
            Divider()
            TimelineView(.periodic(from: received, by: 0.25)) { tick in
                let time = frame.playhead(elapsed: (pausedAt ?? tick.date).timeIntervalSince(received))
                CarInstruments(car: car, time: time)
            }
        }.padding().background(TurboTheme.surface, in: RoundedRectangle(cornerRadius: 22))
        Text("Коснитесь болида или выберите пилота в списке. Позиции на карте приблизительные. Для плавного движения замеры показываются с задержкой в несколько секунд.")
            .font(.footnote).foregroundStyle(TurboTheme.muted)
    }
}

private struct CarInstruments: View {
    let car: TelemetryCar
    let time: Double
    @Environment(\.dynamicTypeSize) private var fontSize

    var body: some View {
        if let sample = car.reading(at: time) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline, spacing: 5) {
                    Text(sample.speed.map(String.init) ?? "—").font(.largeTitle.bold())
                    Text("км/ч").font(.subheadline).foregroundStyle(TurboTheme.muted)
                    if !fontSize.isAccessibilitySize {
                        Spacer()
                        Text("Передача").font(.subheadline).foregroundStyle(TurboTheme.muted)
                        Text(sample.transmission).font(.title2.bold())
                    }
                }
                if fontSize.isAccessibilitySize { LabeledContent("Передача", value: sample.transmission) }
                if sample.speed != nil {
                    speedHistory
                }
                LabeledContent("Обороты", value: sample.rpm.map { "\($0) об/мин" } ?? "—")
                LabeledContent("Газ") {
                    if let gas = sample.throttle {
                        ProgressView(value: Double(gas), total: 100).tint(TurboTheme.accent).frame(maxWidth: 92)
                        Text("\(gas)%")
                    } else { Text("—") }
                }
                LabeledContent("Тормоз", value: sample.braking)
                if let drs = sample.drs, [0, 1, 8, 10, 12, 14].contains(drs) {
                    LabeledContent("DRS", value: drs >= 10 ? "Открыта" : "Закрыта")
                }
            }.font(.subheadline.monospacedDigit())
        } else {
            Text("Нет свежих замеров для \(car.code)").foregroundStyle(TurboTheme.muted)
        }
    }

    @ViewBuilder private var speedHistory: some View {
        let series = car.data.filter { $0.time >= time - 8000 && $0.time <= time && $0.speed != nil }
        let speeds = series.compactMap(\.speed)
        if let low = speeds.min(), let high = speeds.max() {
            let ceiling = max(400, high)
            VStack(alignment: .leading, spacing: 6) {
                LabeledContent("Скорость за 8 с", value: "\(low)–\(high) км/ч").fontWeight(.medium)
                HStack(alignment: .top, spacing: 8) {
                    VStack(alignment: .trailing) {
                        Text(String(ceiling))
                        Spacer()
                        Text(String(ceiling / 2))
                        Spacer()
                        Text("0")
                    }.frame(height: 110)
                    VStack(spacing: 0) {
                        speedPlot(series, ceiling: ceiling).frame(height: 94).padding(.vertical, 8)
                        HStack(spacing: 0) {
                            Text("−8 с")
                            Spacer()
                            Text("−4 с")
                            Spacer()
                            Text("0 с")
                        }
                    }
                }.font(.caption.monospacedDigit()).foregroundStyle(TurboTheme.muted)
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Скорость за последние восемь секунд")
            .accessibilityValue("От \(low) до \(high) км/ч")
        }
    }

    // Redraw at telemetry rate without creating a separate view for each sample.
    private func speedPlot(_ series: [CarReading], ceiling: Int) -> some View {
        Canvas { context, size in
            var grid = Path()
            for fraction in [0.0, 0.5, 1.0] {
                grid.move(to: CGPoint(x: 0, y: size.height * fraction))
                grid.addLine(to: CGPoint(x: size.width, y: size.height * fraction))
            }
            grid.move(to: CGPoint(x: size.width / 2, y: 0))
            grid.addLine(to: CGPoint(x: size.width / 2, y: size.height))
            context.stroke(grid, with: .color(TurboTheme.line), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
            var line = Path()
            var last: Double?
            for sample in series {
                guard let speed = sample.speed else { continue }
                let point = CGPoint(x: (sample.time - time + 8000) / 8000 * size.width,
                                    y: size.height * (1 - Double(max(0, speed)) / Double(ceiling)))
                if let last, sample.time - last < 1200 { line.addLine(to: point) }
                else { line.move(to: point) }
                last = sample.time
            }
            context.stroke(line, with: .color(TurboTheme.accent), style: StrokeStyle(lineWidth: 2.5, lineCap: .round, lineJoin: .round))
            if let end = line.currentPoint {
                context.fill(Path(ellipseIn: CGRect(x: end.x - 4, y: end.y - 4, width: 8, height: 8)), with: .color(TurboTheme.accent))
            }
        }
    }
}
