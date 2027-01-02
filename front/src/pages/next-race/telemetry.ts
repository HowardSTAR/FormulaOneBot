export type Coordinate = [number, number];
type Location = [number, number, number];
type Value = number | null;
type Reading = [number, Value, Value, Value, Value, Value, Value];
export type Car = {
  number: number; code: string; name: string; position: number; color: string | null;
  path: Location[]; data: Reading[];
};
export type Clock = { season: number; round: number; kind: string; start: number };
export type Frame = {
  session: Clock | null; server_time: number; updated?: number; buffer_ms?: number; status: string;
  track: Coordinate[]; drivers: Car[]; reason?: string;
};

export function matchesClock(frame: Frame, clock: Clock) {
  const session = frame.session;
  return session?.season === clock.season && session.round === clock.round
    && session.kind === clock.kind && session.start === clock.start;
}

// Share the Swift playback delay and gap thresholds. All times are milliseconds.
export function playhead(frame: Frame, elapsed: number) {
  if (!frame.updated) return frame.server_time;
  if (frame.status !== 'live') return frame.updated;
  return Math.min(frame.updated, frame.server_time - (frame.buffer_ms ?? 6000) + Math.max(0, elapsed));
}

export function locationAt(path: Location[], time: number, smooth = true): Coordinate | null {
  for (let i = path.length - 1; i >= 0; i--) {
    const [at, x, y] = path[i];
    if (at > time) continue;
    if (time - at > 1500) return null;
    const next = path[i + 1];
    if (!smooth || !next || next[0] <= at || next[0] - at > 1200) return [x, y];
    const fraction = (time-at) / (next[0]-at);
    return [x + fraction * (next[1]-x), y + fraction * (next[2]-y)];
  }
  return null;
}

export function readingAt(car: Car, time: number) {
  for (let i = car.data.length - 1; i >= 0; i--) {
    const row = car.data[i];
    if (row[0] <= time) return time - row[0] <= 1500 ? row : null;
  }
  return null;
}

export function projection(frame: Frame) {
  const route = frame.track.length ? frame.track : frame.drivers.flatMap(d => d.path.map(([,x,y]) => [x,y]));
  if (!route.length) return null;
  const xs = route.map(p => p[0]), ys = route.map(p => p[1]);
  const left = Math.min(...xs), bottom = Math.min(...ys);
  const w = Math.max(...xs) - left, h = Math.max(...ys) - bottom;
  const rotate = h > w;
  const scale = Math.min(544 / Math.max(w,h,1), 256 / Math.max(Math.min(w,h),1));
  return ([x,y]: Coordinate): Coordinate => {
    const dx = (x - left - w/2)*scale, dy = (y - bottom - h/2)*scale;
    return [320 + (rotate ? dy : dx), 180 + (rotate ? dx : -dy)];
  };
}
