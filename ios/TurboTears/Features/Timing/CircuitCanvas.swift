import SwiftUI

extension TelemetryCar {
    var livery: Color {
        guard let color, color.count == 6, let rgb = UInt32(color, radix: 16) else { return TurboTheme.accent }
        return Color(red: Double(rgb >> 16) / 255, green: Double((rgb >> 8) & 255) / 255, blue: Double(rgb & 255) / 255)
    }
}

struct Projection {
    let bounds: TrackBounds
    let size: CGSize
    let zoom: CGFloat
    let offset: CGSize
    let follow: TrackPoint?

    var inset: CGFloat = 30

    func path(_ route: [TrackPoint]) -> Path {
        Path { path in
            path.addLines(route.map(project))
            path.closeSubpath()
        }
    }

    func project(_ p: TrackPoint) -> CGPoint {
        let center = follow ?? bounds.center
        let rotated = bounds.height > bounds.width
        let w = rotated ? bounds.height : bounds.width
        let h = rotated ? bounds.width : bounds.height
        let scale = min(max(1, size.width - 2 * inset) / w, max(1, size.height - 2 * inset) / h) * zoom
        let dx = p.x - center.x, dy = p.y - center.y
        return CGPoint(x: size.width / 2 + (rotated ? dy : dx) * scale + (follow == nil ? offset.width : 0),
                       y: size.height / 2 + (rotated ? dx : -dy) * scale + (follow == nil ? offset.height : 0))
    }
}

struct CircuitCanvas: View {
    let track: [TrackPoint]
    let drivers: [TelemetryCar]
    let bounds: TrackBounds
    let time: Double
    let selected: Int
    let select: (Int) -> Void
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var zoom: CGFloat = 1
    @State private var pan: CGSize = .zero
    @State private var follow = false
    @GestureState private var pinch: CGFloat = 1
    @GestureState private var drag: CGSize = .zero

    private func limited(_ scale: CGFloat) -> CGFloat { min(max(1, scale), 6) }

    private func clamp(_ value: CGSize, size: CGSize, scale: CGFloat) -> CGSize {
        let x = size.width * (scale-1) / 2, y = size.height * (scale-1) / 2
        return CGSize(width: min(x, max(-x, value.width)), height: min(y, max(-y, value.height)))
    }

    private var cars: [(TelemetryCar, TrackPoint)] {
        drivers.compactMap { car in
            car.location(at: time, smooth: !reduceMotion).map { (car, $0) }
        }
    }

    var body: some View {
        let locations = cars
        let focus = locations.first { $0.0.id == selected }?.1
        VStack(spacing: 0) {
            GeometryReader { geo in
                let scale = limited(zoom * pinch)
                let shift = CGSize(width: pan.width + drag.width, height: pan.height + drag.height)
                let view = Projection(bounds: bounds, size: geo.size, zoom: scale,
                                      offset: clamp(shift, size: geo.size, scale: scale), follow: follow ? focus : nil)
                ZStack {
                    if !track.isEmpty {
                        view.path(track).stroke(TurboTheme.line, style: StrokeStyle(lineWidth: 9, lineCap: .round, lineJoin: .round))
                    }
                    Canvas { context, size in
                        if track.isEmpty { drawTraces(&context, view) }
                        for (car, point) in locations where car.id != selected {
                            drawCar(&context, car, at: view.project(point), size: size)
                        }
                        if let (car, point) = locations.first(where: { $0.0.id == selected }) {
                            drawCar(&context, car, at: view.project(point), size: size)
                        }
                    }
                }
                .clipped().contentShape(Rectangle())
                .accessibilityLabel(drivers.isEmpty ? "Схема трассы" : "Схема трассы, болидов с координатами \(locations.count)")
                .accessibilityHint(drivers.isEmpty ? "Под картой есть кнопки масштаба." : "Выберите пилота в списке под картой.")
                .onTapGesture { tap in
                    let candidates = locations.map { car, point in
                        let p = view.project(point)
                        return (car.id, hypot(tap.x-p.x, tap.y-p.y))
                    }
                    if let nearest = candidates.min(by: { $0.1 < $1.1 }), nearest.1 <= 26 { select(nearest.0) }
                }
                .gesture(MagnifyGesture()
                    .updating($pinch) { value, state, _ in state = value.magnification }
                    .onEnded { value in
                        zoom = limited(zoom * value.magnification)
                        pan = clamp(pan, size: geo.size, scale: zoom)
                        if zoom == 1 { follow = false }
                    })
                .gesture(DragGesture(minimumDistance: 6)
                    .updating($drag) { value, state, _ in state = value.translation }
                    .onEnded { value in
                        pan = clamp(.init(width: pan.width + value.translation.width, height: pan.height + value.translation.height),
                                    size: geo.size, scale: zoom)
                    }, isEnabled: zoom > 1 && !follow)
            }
            .frame(height: 246)
            Divider()
            HStack(spacing: 10) {
                Button("Уменьшить", systemImage: "minus") {
                    zoom = limited(zoom / 1.5)
                    if zoom == 1 { pan = .zero; follow = false }
                }.disabled(zoom == 1)
                Button("Увеличить", systemImage: "plus") { zoom = limited(zoom * 1.5) }.disabled(zoom == 6)
                Button("Вся трасса", systemImage: "arrow.down.right.and.arrow.up.left") {
                    pan = .zero; zoom = 1; follow = false
                }.disabled(zoom == 1 && !follow)
                Spacer()
                if !drivers.isEmpty {
                    Button(follow ? "Отключить слежение" : "Следить за болидом",
                           systemImage: follow ? "location.fill" : "location") {
                        follow.toggle()
                        zoom = follow ? max(2.5, zoom) : 1
                        pan = .zero
                    }.disabled(!follow && focus == nil)
                    .accessibilityValue(follow ? "Включено" : "Выключено")
                }
            }.labelStyle(.iconOnly).buttonStyle(.glass).buttonBorderShape(.circle).controlSize(.large).padding(10)
        }.background(TurboTheme.surface, in: RoundedRectangle(cornerRadius: 22))
    }

    private func drawTraces(_ context: inout GraphicsContext, _ view: Projection) {
        let route = StrokeStyle(lineWidth: 9, lineCap: .round, lineJoin: .round)
        for car in drivers {
            var trace = Path()
            var previous: Double?
            for location in car.path where location.time <= time {
                let p = view.project(location.point)
                if let previous, location.time - previous < 1200 { trace.addLine(to: p) }
                else { trace.move(to: p) }
                previous = location.time
            }
            context.stroke(trace, with: .color(TurboTheme.line), style: route)
        }
    }

    private func drawCar(_ context: inout GraphicsContext, _ car: TelemetryCar, at p: CGPoint, size: CGSize) {
        let focused = car.id == selected
        guard p.x >= -8, p.y >= -8, p.x <= size.width + 8, p.y <= size.height + 8 else { return }
        let r: CGFloat = focused ? 8 : 5
        let dot = Path(ellipseIn: CGRect(x: p.x-r, y: p.y-r, width: r*2, height: r*2))
        context.stroke(dot, with: .color(TurboTheme.surface), lineWidth: 5)
        context.fill(dot, with: .color(car.livery))
        context.stroke(dot, with: .color(TurboTheme.ink), lineWidth: focused ? 2 : 1)
        if focused {
            let rect = CGRect(x: min(max(2, p.x - 23), size.width-48), y: p.y < 38 ? p.y + 13 : p.y-36,
                              width: 46, height: 23)
            context.fill(Path(roundedRect: rect, cornerRadius: 7), with: .color(TurboTheme.ink))
            context.draw(Text(car.code).font(.system(size: 13, weight: .bold)).foregroundColor(TurboTheme.surface),
                         at: CGPoint(x: rect.midX, y: rect.midY))
        }
    }
}
