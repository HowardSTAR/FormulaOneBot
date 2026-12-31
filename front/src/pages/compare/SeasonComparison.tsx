import { TablePosition } from '../../components/TablePosition';
import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { DriverPortrait } from '../../components/DriverPortrait';
import { DriverTitles } from '../../components/DriverTitles';
import { YearSelect } from '../../components/YearSelect';
import { ApiError, apiRequest } from '../../helpers/api';
import { useLanguage } from '../../helpers/language';
import { getTheme, subscribeTheme } from '../../helpers/theme';
import type { useDriverTitles } from '../../helpers/useDriverTitles';
import { homeTeamIdentity } from '../index/team-identity';
import { CompareParticipantPicker, type ComparisonOption } from './CompareParticipantPicker';
import { ComparisonChart } from './ComparisonChart';
import { assignDriverColors, chartSeriesColor, seasonProgress, type SeasonMetric, type SeasonRace, type DriverOption } from './compareModel';

type Entry = ComparisonOption & { season: number; driverId: string };
type Result = {
  standing: { position: number | null; points: number; wins: number; teams: string[] };
  races: SeasonRace[];
};
type Participant = Entry & { result?: Result | null };
const concurrentLoads = 2;
const currentYear = new Date().getFullYear();

export function SeasonComparison({ initialYear, champions }: {
  initialYear: number; champions: ReturnType<typeof useDriverTitles>;
}) {
  const { t, locale } = useLanguage();
  const theme = useSyncExternalStore(subscribeTheme, getTheme);
  const [year, setYear] = useState(Math.min(initialYear, currentYear));
  const [roster, setRoster] = useState<(DriverOption & { driverId: string })[] | null>();
  const [picker, setPicker] = useState<'first' | 'year'>();
  const [selected, setSelected] = useState<Participant[]>([]);
  const [attempt, setAttempt] = useState(0);
  const [metric, setMetric] = useState<SeasonMetric>('wins');
  const [showPercent, setShowPercent] = useState(false);
  const percent = showPercent && metric !== 'points';
  const controls = useRef<HTMLElement>(null);
  const trigger = useRef<HTMLButtonElement | null>(null);
  const { titles, failed, retry } = champions;

  useEffect(() => {
    let active = true;
    apiRequest<{ drivers: DriverOption[] }>('/api/drivers', { season: year })
      .then(data => { if (active) setRoster(data.drivers.filter((d): d is DriverOption & { driverId: string } => !!d.driverId)); })
      .catch(() => { if (active) setRoster(null); });
    return () => { active = false; };
  }, [year, attempt]);

  const selectedCodes = new Set(selected.map(item => item.code));
  const firstTitles = Object.values(titles).filter(d => !selectedCodes.has(`${d.driverId}:${d.years[0]}`));
  const available = (roster || []).filter(d => !selectedCodes.has(`${d.driverId}:${year}`));
  const options: Entry[] = picker === 'first'
    ? firstTitles.sort((a,b) => b.years[0] - a.years[0]).map(d => ({
        ...d, season: d.years[0], portraitCode: d.code, code: `${d.driverId}:${d.years[0]}`,
      }))
    : available.map(d => ({
        ...d, portraitCode: d.code, team: d.constructorName,
        season: year, code: `${d.driverId}:${year}`, years: titles[d.driverId]?.years,
      }));

  const close = () => {
    setPicker(undefined);
    requestAnimationFrame(() => {
      if (trigger.current && !trigger.current.disabled) trigger.current.focus();
      else controls.current?.focus();
    });
  };
  // Use the selection as the queue so removing a waiting driver cancels its load.
  const loading = useRef(new Set<Participant>());
  // A response can arrive before React commits the previous update. Keep a
  // completed entry out of the queue even if a pending render still sees it.
  const completed = useRef(new WeakSet<Participant>());
  const retried = useRef(new WeakSet<Participant>());
  const [pausedUntil, setPausedUntil] = useState(0);
  useEffect(() => {
    if (!pausedUntil) return;
    const timer = window.setTimeout(() => setPausedUntil(0), pausedUntil - Date.now());
    return () => window.clearTimeout(timer);
  }, [pausedUntil]);
  useEffect(() => {
    if (pausedUntil) return;
    const active = loading.current;
    for (const entry of selected) {
      if (active.size >= concurrentLoads) break;
      if (entry.result !== undefined || active.has(entry) || completed.current.has(entry)) continue;
      active.add(entry);
      const finish = (result: Result | null) => {
        completed.current.add(entry);
        active.delete(entry);
        setSelected(items => items.map(item => item === entry ? { ...item, result } : item));
      };
      apiRequest<Result>('/api/driver-season', { season: entry.season, driverId: entry.driverId }, 'GET', 45000)
        .then(finish, (error: unknown) => {
          if (error instanceof ApiError && error.status === 429) {
            // Pause the entire queue when the archive throttles a large selection.
            setPausedUntil(Date.now() + 60_000);
            if (!retried.current.has(entry)) {
              retried.current.add(entry);
              active.delete(entry);
              return;
            }
          }
          finish(null);
        });
    }
  }, [selected, pausedUntil]);

  const add = (codes: string[]) => {
    const entries = options.filter(d => codes.includes(d.code));
    setSelected(items => [...items, ...entries]);
    close();
  };
  const colors = assignDriverColors(selected.map(d => ({ ...d, constructorName: d.result?.standing.teams[0] || d.team })));
  const ready = selected.filter((d): d is Participant & { result: Result } => !!d.result);
  const series = ready.map(d => ({
    code: d.code, color: chartSeriesColor(colors[d.code], theme === 'dark'),
    name: `${d.name} · ${d.season}`, history: seasonProgress(d.result.races, metric, percent),
  }));
  const labels = Array.from({ length: Math.max(0, ...series.map(s => s.history.length)) }, (_, i) => String(i + 1));
  const metrics = { wins: t('Победы'), podiums: t('Подиумы'), points: t('Очки') };
  const caption = percent ? (metric === 'wins' ? t('Процент побед') : t('Процент подиумов')) : metrics[metric];
  const format = (value: number | null | undefined) => value == null ? '—' :
    percent ? `${value.toLocaleString(locale)}%` : value;
  const pending = selected.filter(item => item.result === undefined).length;
  return <>
    <section ref={controls} className="comparison-controls" tabIndex={-1} aria-labelledby="years-title">
      <div className="comparison-section-top">
        <h2 id="years-title">{t('Разные сезоны')}</h2>
        <button type="button" className="comparison-add" disabled={!firstTitles.length}
          aria-haspopup="dialog" onClick={e => { trigger.current = e.currentTarget; setPicker('first'); }}>
          {t('Первые титулы')}
        </button>
      </div>
      {failed && <div role="alert" className="comparison-error">{t('Не удалось загрузить чемпионов.')}<button onClick={retry}>{t('Повторить')}</button></div>}
      <div className="comparison-tools">
        <YearSelect value={year} minYear={1950} maxYear={currentYear} showCurrentYearBtn={false}
          onChange={value => { if (value !== year) { setRoster(undefined); setYear(value); } }} />
        <button type="button" className="comparison-add" disabled={!available.length}
          aria-haspopup="dialog" onClick={e => { trigger.current = e.currentTarget; setPicker('year'); }}>
          {t('Добавить пилотов')}
        </button>
        <span className="comparison-note" role="status">{roster === undefined ? t('Загрузка…') : roster?.length === 0 ? t('В этом сезоне пока нет участников') : t('Выбрано: ') + selected.length}</span>
        {!!selected.length && <button type="button" className="comparison-clear" onClick={() => setSelected([])}>{t('Очистить сравнение')}</button>}
      </div>
      {!!pending && <p className="comparison-note" role="status">{t('Загружено')} {t('{{0}} из {{1}}', [ready.length, selected.length])}{!!pausedUntil && ' · ' + t('Архив занят. Загрузка продолжится через минуту.')}</p>}
      {selected.some(item => item.result === null) && <button type="button" className="comparison-clear"
        onClick={() => setSelected(items => items.map(item => item.result === null ? { ...item, result: undefined } : item))}>
        {t('Повторить неудачные загрузки')}
      </button>}
      {roster === null && <div role="alert" className="comparison-error">{t('Не удалось загрузить пилотов выбранного сезона.')}<button onClick={() => { setRoster(undefined); setAttempt(n => n + 1); }}>{t('Повторить')}</button></div>}
      {picker && <CompareParticipantPicker season={year} teamMode={false} options={options} onAdd={add} onClose={close} />}
      <div className="comparison-participants">
        {selected.map(d => <article key={d.code} className="comparison-participant entrant-highlight" data-team={homeTeamIdentity('', d.result?.standing.teams[0] || d.team || '')}>
          <DriverPortrait code={d.portraitCode} name={d.name} season={d.season} src={d.imageUrl} />
          <div className="comparison-person-copy">
            <span className="comparison-code"><i aria-hidden="true" style={{ background: colors[d.code] }} />{d.season}</span>
            <h3>{d.name}</h3>
            <DriverTitles years={titles[d.driverId]?.years} season={d.season} />
            {d.result ? <p>{d.result.standing.teams.join(' / ')}</p> : d.result === null ?
              <div role="alert"><p>{t('Результаты пилота временно недоступны')}</p>
                <button className="comparison-add" onClick={() => {
                  const entry = { ...d, result: undefined };
                  setSelected(items => items.map(item => item === d ? entry : item));
                }}>{t('Повторить')}</button>
              </div> : <p role="status">{t('Загрузка…')}</p>}
          </div>
          <button type="button" className="comparison-remove" aria-label={t('Удалить {{0}} из сравнения', [`${d.name} · ${d.season}`])}
            onClick={() => setSelected(items => items.filter(item => item.code !== d.code))}>×</button>
        </article>)}
      </div>
    </section>
    {!!ready.length && <section className="comparison-ranking">
      <h2>{t('Сводная таблица')}</h2>
      <p className="comparison-note">{t('Системы начисления очков менялись. В таблице приведены очки чемпионата по правилам каждого сезона.')}</p>
      <div className="comparison-table-scroll" tabIndex={0} role="region" aria-label={t('Сводная таблица участников')}>
        <table><thead><tr><th>{t('Пилот')}</th><th>{t('Место')}</th><th>{t('Победы')}</th><th>{t('Подиумы')}</th><th>{t('Очки')}</th></tr></thead>
          <tbody>{ready.map(({ code, name, season, result: { standing, races } }) => <tr key={code}>
            <th scope="row">{name} · {season}</th><td><TablePosition place={standing.position} /></td><td>{standing.wins}</td>
            <td>{races.filter(r => r?.finish && r.finish <= 3).length}</td><td>{standing.points}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </section>}
    {!!labels.length && <section className="comparison-chart">
      <ComparisonChart cumulative labels={labels} visibleSeries={series} description={caption} percent={percent}
        heading={t('Итог после каждого этапа')}
        note={percent ? t('Доля от числа стартов к этому этапу. Сходы учитываются, пропущенные гонки и спринты исключены.') :
          t('Этапы сопоставлены по номеру. На графике учитываются только основные гонки, без спринтов и корректировок.')}>
        <div className="chart-metrics" role="group" aria-label={t('Показатель')}>
          {(['wins', 'podiums', 'points'] as const).map(key => <button key={key} type="button" aria-pressed={metric === key} onClick={() => setMetric(key)}>{metrics[key]}</button>)}
          <button type="button" className="chart-percent" aria-pressed={percent} disabled={metric === 'points'}
            title={t('В процентах от числа стартов')} aria-label={t('В процентах от числа стартов')} onClick={() => setShowPercent(!showPercent)}>%</button>
        </div>
      </ComparisonChart>
      <details className="comparison-exact"><summary>{t('Результаты по этапам')}</summary>
        <div className="comparison-table-scroll" tabIndex={0} role="region" aria-label={caption}>
          <table><caption>{caption}</caption><thead><tr><th>{t('Этап')}</th>{series.map(s => <th key={s.code}>{s.name}</th>)}</tr></thead>
            <tbody>{labels.map((label, index) => <tr key={label}><th scope="row">{label}</th>
              {series.map((s, i) => <td key={s.code}>{format(s.history[index])}<small>{ready[i].result.races[index]?.race}</small></td>)}
            </tr>)}</tbody>
          </table>
        </div>
      </details>
    </section>}
  </>;
}
