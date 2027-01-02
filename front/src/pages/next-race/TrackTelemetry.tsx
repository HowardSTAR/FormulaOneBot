import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../helpers/api';
import { useLanguage } from '../../helpers/language';
import { visibleInterval } from '../../helpers/visibleInterval';
import { locationAt, matchesClock, playhead, projection, readingAt, type Clock, type Frame } from './telemetry';
import './telemetry.css';

type Snapshot = { frame: Frame; received: number };

function useFeed(clock: Clock, paused: boolean) {
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [failed, setFailed] = useState(false);
  const { season, round, kind, start } = clock;
  useEffect(() => {
    if (paused) return;
    let active = true, busy = false, retry = 0;
    async function update() {
      if (busy || document.hidden || Date.now() < retry) return;
      busy = true;
      try {
        const frame = await apiRequest<Frame>('/api/v1/live-telemetry', {}, 'GET', 15000);
        if (!active) return;
        if (!matchesClock(frame, {season, round, kind, start})) {
          setSnapshot(undefined);
          return;
        }
        if (frame.reason === 'access' && frame.status !== 'live') retry = Date.now() + 60000;
        setSnapshot({frame, received: performance.now()});
        setFailed(false);
      } catch {
        if (active) setFailed(true);
      } finally { busy = false; }
    }
    void update();
    const stop = visibleInterval(update, 3000);
    return () => {active = false; stop();};
  }, [season, round, kind, start, paused]);
  return {snapshot, failed};
}

function Track({frame, time, selected, select, smooth}: {
  frame: Frame; time: number; selected: number; select: (n: number) => void; smooth: boolean;
}) {
  const { language } = useLanguage();
  const en = language === 'en';
  const project = useMemo(() => projection(frame), [frame]);
  const route = useMemo(() => project && frame.track.map(p => project(p).join(',')).join(' '), [project, frame]);
  if (!project) return <p>{en ? 'Waiting for locations' : 'Ждём координаты болидов'}</p>;
  const markers = frame.drivers.flatMap(car => {
    const point = locationAt(car.path, time, smooth);
    if (!point) return [];
    const [x,y] = project(point);
    return [{x, y, car}];
  }).sort((a,b) => Number(a.car.number === selected) - Number(b.car.number === selected));
  return <div>
    <svg viewBox="0 0 640 360" role="img" aria-label={en ? 'Approximate car positions' : 'Примерные позиции болидов'}
      onClick={event => {
        const transform = event.currentTarget.getScreenCTM();
        if (!transform) return;
        const p = new DOMPoint(event.clientX,event.clientY).matrixTransform(transform.inverse());
        const nearest = markers.map(({x,y,car}) => ({car, distance: Math.hypot(x-p.x,y-p.y)}))
          .sort((a,b) => a.distance - b.distance)[0];
        if (nearest && nearest.distance * transform.a <= 25) select(nearest.car.number);
      }}>
      {route ? <polygon points={route} /> : frame.drivers.map(car =>
        <path key={car.number} d={car.path.map(([t,x,y],i) => t > time ? '' :
          (!i || t - car.path[i-1][0] > 1200 ? 'M' : 'L') + project([x,y]).join(',')).join(' ')} />)}
      {markers.map(({x,y,car}) => {
        const active = selected === car.number;
        return <g key={car.number} transform={'translate(' + x + ' ' + y + ')'}>
          <circle r={active ? 14 : 9} fill={car.color ? '#' + car.color : 'var(--design-accent)'} />
          {active && <g transform={'translate(0 ' + (y < 62 ? 42 : -42) + ')'}>
            <rect x="-42" y="-20" width="84" height="40" rx="10" />
            <text textAnchor="middle" y="9">{car.code}</text>
          </g>}
        </g>;
      })}
    </svg>
    {!route && <p>{en ? 'Showing traces until the first complete lap.' : 'До первого полного круга видны только траектории.'}</p>}
  </div>;
}

function Instruments({snapshot, paused, onPause, failed, driver}: {
  snapshot: Snapshot; paused: boolean; onPause: () => void; failed: boolean; driver: number;
}) {
  const {language, locale} = useLanguage();
  const en = language === 'en';
  const [chosen, select] = useState(driver);
  const [tick, setTick] = useState(snapshot.received);
  const [reduce, setReduce] = useState(() => matchMedia('(prefers-reduced-motion: reduce)').matches);
  useEffect(() => {
    const media = matchMedia('(prefers-reduced-motion: reduce)');
    const update = () => setReduce(media.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);
  useEffect(() => {
    if (paused) return;
    const stop = visibleInterval(() => setTick(performance.now()), reduce ? 500 : 50);
    return stop;
  }, [paused, reduce]);
  const {frame, received} = snapshot;
  const elapsed = Math.max(0, tick - received);
  const time = playhead(frame, elapsed);
  const stale = failed || frame.status !== 'live' || frame.server_time + elapsed - time > 15000;
  const car = frame.drivers.find(d => d.number === chosen) ?? frame.drivers[0];
  const sample = readingAt(car,time);
  const [, speed, gear, rpm, throttle, brake, drs] = sample ?? [];
  const status = paused ? (en ? 'Paused' : 'Пауза') : stale ? (en ? 'Delayed data' : 'Данные устарели') : 'OpenF1';
  return <div className="telemetry-grid">
    <Track frame={frame} time={time} selected={car.number} select={select} smooth={!reduce} />
    <div className="telemetry-readings">
      <select value={car.number} onChange={event => select(Number(event.target.value))}
        aria-label={en ? 'Choose driver' : 'Выбрать пилота'}>
        {frame.drivers.map(d => <option key={d.number} value={d.number}>P{d.position} · {d.code} · {d.name}</option>)}
      </select>
      {sample ? <>
        <div className="telemetry-speed"><b>{speed ?? '—'}</b> {en ? 'km/h' : 'км/ч'}</div>
        <dl>
          <div><dt>{en ? 'Gear' : 'Передача'}</dt><dd>{gear === 0 ? 'N' : gear ?? '—'}</dd></div>
          <div><dt>{en ? 'Engine' : 'Обороты'}</dt><dd>{rpm ?? '—'} {en ? 'rpm' : 'об/мин'}</dd></div>
          <div><dt>{en ? 'Throttle' : 'Газ'}</dt><dd>{throttle == null ? '—' : throttle+'%'}</dd></div>
          <div><dt>{en ? 'Brake' : 'Тормоз'}</dt><dd>{brake == null ? '—' : brake ? (en ? 'On' : 'Нажат') : (en ? 'Off' : 'Отпущен')}</dd></div>
          {drs != null && [0,1,8,10,12,14].includes(drs) && <div><dt>DRS</dt>
            <dd>{drs >= 10 ? (en ? 'Open' : 'Открыта') : (en ? 'Closed' : 'Закрыта')}</dd></div>}
        </dl>
      </> : <p>{en ? 'No recent samples' : 'Нет свежих замеров'}</p>}
      <div className="telemetry-tools">
        <span>{status} · {new Date(time).toLocaleTimeString(locale)}</span>
        <button type="button" className="weekend-secondary" onClick={onPause}>
          {paused ? (en ? 'Resume' : 'Продолжить') : (en ? 'Pause' : 'Пауза')}
        </button>
      </div>
    </div>
  </div>;
}

export function TrackTelemetry({clock}: {clock: Clock}) {
  const {language} = useLanguage();
  const en = language === 'en';
  const [params] = useSearchParams();
  const linked = params.get('view') === 'telemetry';
  const [open, setOpen] = useState(linked);
  const [paused, setPaused] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const {snapshot, failed} = useFeed(clock, paused || !open);
  useEffect(() => {
    if (linked) container.current?.scrollIntoView({block:'start'});
  }, [linked]);
  return <div ref={container} className="weekend-telemetry">
    <button className="weekend-secondary" type="button" aria-expanded={open} onClick={() => {
      setOpen(!open);
      setPaused(false);
    }}>{open ? (en ? 'Hide map' : 'Скрыть карту') : (en ? 'Track map and telemetry' : 'Карта и телеметрия')}</button>
    {open && (snapshot?.frame.updated && snapshot.frame.drivers.length ?
      <>
        <Instruments snapshot={snapshot} paused={paused} onPause={() => setPaused(!paused)}
          driver={Number(params.get('driver'))} failed={failed} />
        <p>{en ? 'Approximate positions, delayed by a few seconds. Select a car on the map or in the list.' :
          'Позиции приблизительные, с задержкой в несколько секунд. Выберите болид на карте или в списке.'}</p>
      </> :
      <p role="status">{failed ? (en ? 'Connection lost. Retrying.' : 'Нет связи. Повторяем запрос.')
        : snapshot?.frame.reason === 'access' ? (en ? 'Live data unavailable' : 'Нет доступа к трансляции')
        : (en ? 'Waiting for telemetry' : 'Ждём телеметрию')}</p>)}
  </div>;
}
