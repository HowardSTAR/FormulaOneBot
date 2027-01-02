import { useEffect, useState } from 'react';
import { apiRequest } from '../../helpers/api';
import { useLanguage } from '../../helpers/language';
import { visibleInterval } from '../../helpers/visibleInterval';
import { TrackTelemetry } from './TrackTelemetry';

type TimingRow = {
  number: number; code: string; name: string; position: number;
  last: number | null; best: number | null; gap: string | null; interval: string | null;
};
type Timing = {
  session: { season: number; round: number; kind: string; label: string; start: number } | null;
  drivers: TimingRow[]; status: string; updated?: number; lap?: number; flag?: string; reason?: string;
};

function duration(seconds: number | null) {
  if (!seconds) return '—';
  const ms = Math.round(seconds * 1000);
  return Math.floor(ms / 60000) + ':' + String(Math.floor(ms / 1000) % 60).padStart(2, '0')
    + '.' + String(ms % 1000).padStart(3, '0');
}

export function LiveTiming({season, round}: {season: number; round: number}) {
  const {language, locale, t} = useLanguage();
  const en = language === 'en';
  const [board, setBoard] = useState<Timing | null>(null);
  const [all, setAll] = useState(false);
  useEffect(() => {
    let active = true;
    let loading = false;
    const update = async () => {
      if (document.hidden || loading) return;
      loading = true;
      try {
        const data = await apiRequest<Timing>('/api/v1/live-timing', {}, 'GET', 20000);
        if (!active) return;
        const matches = data.session?.season === season && data.session.round === round;
        setBoard(matches && data.status !== 'scheduled' && Array.isArray(data.drivers) ? data : null);
      } catch {
        if (active) setBoard(previous => previous && {...previous, status: 'stale'});
      } finally {
        loading = false;
      }
    };
    void update();
    const stop = visibleInterval(update, 12000);
    return () => {active = false; stop();};
  }, [season, round]);

  if (!board?.session || board.session.season !== season || board.session.round !== round) return null;
  const racing = ['race', 'sprint'].includes(board.session.kind);
  const status = board.status === 'finished' ? (en ? 'Provisional finish' : 'Финиш · предварительно')
    : board.status === 'stale' ? (en ? 'Delayed data' : 'Данные устарели')
    : board.status === 'waiting' ? (en ? 'Waiting for positions' : 'Ждём позиции')
    : board.status === 'unavailable' ? (en ? 'Timing unavailable' : 'Тайминг недоступен')
    : board.flag === 'RED' ? (en ? 'Red flag' : 'Красный флаг')
    : board.flag?.includes('YELLOW') ? (en ? 'Yellow flag' : 'Жёлтый флаг')
    : board.lap ? (en ? 'Lap ' : 'Круг ') + board.lap : (en ? 'Live' : 'В эфире');
  const label = en ? 'Live timing' : 'Лайв-тайминг';
  return <section className="weekend-timing weekend-panel" aria-label={label}>
    <header className="weekend-section-head">
      <h2>{label}</h2>
      <strong>{t(board.session.label)} · {status}</strong>
    </header>
    {board.status !== 'finished' && <TrackTelemetry key={board.session.kind + board.session.start} clock={board.session} />}
    {board.drivers.length > 0 && <table aria-label={en ? 'Driver positions' : 'Позиции пилотов'}>
      <thead><tr>
        <th scope="col">№</th><th scope="col">{en ? 'Driver' : 'Пилот'}</th>
        <th scope="col">{racing ? (en ? 'Gap' : 'Отрыв') : (en ? 'Best' : 'Лучший')}</th>
        <th scope="col">{en ? 'Last lap' : 'Посл. круг'}</th>
      </tr></thead>
      <tbody>{(all ? board.drivers : board.drivers.slice(0, 3)).map(row =>
        <tr key={row.number}>
          <td>{row.position}</td>
          <th scope="row" aria-label={row.code + ' ' + row.name}><span>{row.code}</span> <span>{row.name}</span></th>
          <td>{racing ? row.position === 1 ? (en ? 'Leader' : 'Лидер') : row.gap || '—' : duration(row.best)}</td>
          <td>{duration(row.last)}</td>
        </tr>)}</tbody>
    </table>}
    <footer>
      {board.updated && <span>OpenF1 · <time dateTime={new Date(board.updated * 1000).toISOString()}>
        {new Date(board.updated * 1000).toLocaleTimeString(locale)}
      </time></span>}
      {board.drivers.length > 3 && <button className="weekend-secondary" aria-expanded={all}
        onClick={() => setAll(!all)}>{all ? (en ? 'Top three' : 'Тройка лидеров') : (en ? 'All drivers' : 'Все пилоты')}</button>}
    </footer>
  </section>;
}
