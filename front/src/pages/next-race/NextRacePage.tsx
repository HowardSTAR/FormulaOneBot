import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { RaceFlagBackdrop } from '../../components/RaceFlagBackdrop';
import { AnimatedTrackMap } from '../../components/AnimatedTrackMap';
import { DetailedTrackMap } from '../../components/DetailedTrackMap';
import { CalendarDownload } from '../../components/CalendarDownload';
import { getCircuitInsightsRu } from '../../assets/circuitInsightsRu';
import { apiRequest } from '../../helpers/api';
import { useHeroData } from '../../context/useHeroData';
import { visibleInterval } from '../../helpers/visibleInterval';
import { formatTimezoneLabel } from '../../helpers/timezone';
import { useVisibleClock } from '../../helpers/useVisibleClock';
import type { NextRaceResponse, SessionItem } from '../../context/HeroDataContext';
import { sessionStart, sortedWeekend, stageSelection, matchesWeekendStage, weekendSession, weekendSessionLink, type StageSelection } from './weekend-model';
import { WeekendCircuitInfo, WeekendCircuitStats } from './WeekendCircuitInfo';
import { WeekendSessionResults } from './WeekendSessionResults';
import { LiveTiming } from './LiveTiming';
import { useCircuitProfile } from './useCircuitProfile';
import './weekend.css';

type Race = NextRaceResponse & { sessions?: SessionItem[]; event_format?: string };
type Loaded = { race: Race; sessions: SessionItem[]; scheduleFailed: boolean };
type State = { status: 'loading' } | { status: 'error'; message: string } | ({ status: 'ready' } & Loaded);

function WeekendStatus({ title, message, retry, loading = false }: { title: string; message: string; retry?: () => void; loading?: boolean }) {
  const { t: translatePage } = usePageLanguage();
  return <section className="weekend-status weekend-panel" aria-busy={loading} role={retry ? 'alert' : undefined}>
    <h2>{translatePage(title)}</h2><p role={loading ? 'status' : undefined}>{translatePage(message)}</p>
    <div>{retry && <button type="button" className="weekend-button" onClick={retry}>{translatePage("Повторить загрузку")}</button>}<Link className="weekend-secondary" to="/season">{translatePage("Открыть календарь ")}<span aria-hidden="true">↗</span></Link></div>
  </section>;
}

function WeekendHeading({ season, round }: { season?: number; round?: number }) {
  const { t: translatePage } = usePageLanguage();
  return <header className="weekend-heading"><h1 tabIndex={-1}>{translatePage("Уик-энд")}{season && <span className="weekend-season">{season}</span>}</h1><Link to={season && round ? `/season?year=${season}&round=${round}&filter=all` : '/season'} className="weekend-secondary">{translatePage("Календарь ")}<span aria-hidden="true">↗</span></Link></header>;
}

function WeekendContent({ selection }: { selection: Exclude<StageSelection, { kind: 'invalid' }> }) {
  const { t: translatePage, locale: interfaceLocale } = usePageLanguage();
  const [params] = useSearchParams();
  const season = selection.kind === 'selected' ? selection.season : null;
  const round = selection.kind === 'selected' ? selection.round : null;
  const [state, setState] = useState<State>({ status: 'loading' });
  const [revision, setRevision] = useState(0);
  const selectedSession = params.get('session');
  const previousSession = useRef(selectedSession);
  const { userTz: timezone } = useHeroData();
  const now = useVisibleClock(30000);
  const retry = () => { setState({ status: 'loading' }); setRevision(value => value + 1); };

  useEffect(() => {
    if (previousSession.current && !selectedSession) document.querySelector<HTMLElement>('.weekend-heading h1')?.focus();
    previousSession.current = selectedSession;
  }, [selectedSession]);

  useEffect(() => {
    let active = true;
    const load = async () => {
      try {
        let race: Race;
        if (season && round) {
          const selected = await apiRequest<Race>('/api/race-details', { season, round });
          if (!matchesWeekendStage(selected, season, round)) throw new Error('Источник вернул другой этап. Повторите загрузку или выберите гонку в календаре.');
          race = { ...selected, status: 'ok', season };
        } else {
          race = await apiRequest<Race>('/api/next-race');
        }
        if (race.status === 'season_finished') {
          if (active) setState({ status: 'ready', race, sessions: [], scheduleFailed: false });
          return;
        }
        if (race.status !== 'ok') throw new Error('Не удалось получить сведения об этапе.');
        let sessions = race.sessions || [];
        let scheduleFailed = false;
        if (!season && !race.is_cancelled && race.season && race.round) {
          try {
            const schedule = await apiRequest<{ sessions?: SessionItem[] }>('/api/weekend-schedule', { season: race.season, round_number: race.round });
            sessions = schedule.sessions || [];
          } catch { scheduleFailed = true; }
        }
        if (active) setState({ status: 'ready', race, sessions: sortedWeekend(sessions), scheduleFailed });
      } catch (error) {
        if (active) setState(previous => previous.status === 'ready' && previous.race.season === season && previous.race.round === round
          ? previous : { status: 'error', message: error instanceof Error ? error.message : 'Не удалось загрузить этап.' });
      }
    };
    void load();
    const stop = visibleInterval(() => setRevision(value => value + 1), 300000);
    return () => { active = false; stop(); };
  }, [season, round, revision]);

  const profileState = useCircuitProfile(state.status === 'ready' ? state.race.season : undefined, state.status === 'ready' ? state.race.round : undefined, state.status === 'ready' ? state.race.event_name : undefined);

  if (state.status === 'loading') return <main className="weekend-page"><WeekendHeading season={season ?? undefined} /><WeekendStatus title={translatePage("Загружаем уик-энд…")} message={translatePage("Расписание, старт гонки и схема трассы появятся здесь.")} loading /></main>;
  if (state.status === 'error') return <main className="weekend-page"><WeekendHeading /><WeekendStatus title={translatePage("Не удалось загрузить этап")} message={translatePage(state.message)} retry={retry} /></main>;
  const { race, sessions, scheduleFailed } = state;
  if (race.status === 'season_finished') return <main className="weekend-page"><WeekendHeading season={race.season} round={race.round} /><WeekendStatus title={translatePage("Сезон завершён")} message={translatePage("Результаты прошедших этапов доступны в календаре. До встречи в новом сезоне.")} /></main>;

  const next = sessions.find(session => (sessionStart(session) ?? -Infinity) > now);
  const raceSession = sessions.find(session => /^(гонка|race)$/i.test(session.name.trim()));
  const start = raceSession?.utc_iso || race.race_start_utc;
  const raceStart = start && sessionStart({ name: 'Гонка', utc_iso: start }) !== null ? start : null;
  const publishedDate = /^\d{4}-\d{2}-\d{2}$/.test(race.date || '') && Number.isFinite(Date.parse(race.date!)) ? race.date : null;
  const insights = getCircuitInsightsRu({ season: race.season, eventName: race.event_name || '', country: race.country || '', location: race.location || '', eventFormat: race.event_format, sessionsCount: sessions.length });
  const circuitProfile = profileState.profile;

  if ((selectedSession || params.get('results') === '1') && !race.is_cancelled && race.season && race.round) return <WeekendSessionResults
    key={`${race.season}:${race.round}:${selectedSession}`} selected={selectedSession || ''} now={now}
    season={race.season} round={race.round} eventName={race.event_name || 'Этап'} sessions={sessions} />;
  const dated = sessions.flatMap(session => { const start = sessionStart(session); return start === null ? [] : [start]; });
  const weekendDates = dated.length ? new Intl.DateTimeFormat(interfaceLocale, { timeZone: timezone, day: 'numeric', month: 'long' }).formatRange(new Date(Math.min(...dated)), new Date(Math.max(...dated))) : null;

  return <main className="weekend-page">
    <WeekendHeading season={race.season} round={race.round} />
    <section className="weekend-hero race-flag-scene" aria-labelledby="weekend-race-title">
      <RaceFlagBackdrop country={race.country} eventName={race.event_name} />
      <div className="weekend-hero-copy">
        <h2 id="weekend-race-title">{race.event_name || translatePage("Название уточняется")}</h2>
        <p className="weekend-location"><span>{[race.location, race.country].filter(Boolean).join(' · ') || translatePage("Место уточняется")}</span>{race.round && <span>{translatePage("Этап ")}{race.round}</span>}</p>
        {weekendDates && <p className="weekend-dates">{weekendDates}</p>}
      </div>
      <div className="weekend-circuit-summary">
        <WeekendCircuitStats insights={insights} limit={3} />
      </div>
      <div className="weekend-race-start"><span>{race.is_cancelled ? translatePage("Статус") : translatePage("Старт гонки")}</span>
        {race.is_cancelled ? <strong>{translatePage("Отменён организатором")}</strong> : raceStart ? <time dateTime={raceStart}><span className="weekend-start-date">{new Date(raceStart).toLocaleDateString(interfaceLocale, { timeZone: timezone, day: 'numeric', month: 'long' })}</span><strong className="weekend-start-time">{new Date(raceStart).toLocaleTimeString(interfaceLocale, { timeZone: timezone, hour: '2-digit', minute: '2-digit' })}</strong><span className="weekend-timezone">{formatTimezoneLabel(timezone, interfaceLocale)}</span></time> : publishedDate ? <time dateTime={publishedDate}><strong>{new Date(publishedDate).toLocaleDateString(interfaceLocale, { timeZone: 'UTC', day: 'numeric', month: 'long' })}</strong><span className="weekend-timezone">{translatePage("Время уточняется")}</span></time> : <strong>{translatePage("Время уточняется")}</strong>}
      </div>
      <div className="weekend-track">
        {race.event_name ? <DetailedTrackMap key={`${race.event_name}:${race.season}`} eventName={race.event_name} location={race.location} season={race.season ?? 0} triggerLabel={translatePage("Статистика трассы")} dialogTitle={circuitProfile?.name} preview={<AnimatedTrackMap fitRoute eventName={race.event_name} location={race.location} season={race.season} className="weekend-track-map" svgClassName="weekend-track-svg" loadingClassName="weekend-track-loading" />}><WeekendCircuitInfo insights={insights} profile={circuitProfile} season={race.season ?? 0} loading={profileState.loading} error={profileState.error} retry={profileState.retry} /></DetailedTrackMap> : <p>{translatePage("Схема появится после публикации этапа.")}</p>}
      </div>
    </section>

    {!race.is_cancelled && race.season && race.round && <LiveTiming
      key={`${race.season}:${race.round}`} season={race.season} round={race.round} />}
    <section className="weekend-schedule weekend-panel" aria-labelledby="weekend-schedule-title">
      <header className="weekend-section-head"><div><h2 id="weekend-schedule-title">{translatePage("Расписание сессий")}</h2><p>{formatTimezoneLabel(timezone, interfaceLocale)}{translatePage(" · все даты в вашем часовом поясе")}</p></div>
        {!race.is_cancelled && <CalendarDownload title={race.event_name || translatePage("Этап")} season={race.season ?? 0} round={race.round ?? 0} sessions={sessions} />}
      </header>
      {race.is_cancelled ? <p className="weekend-empty">{translatePage("Этап отменён. Сессии не состоятся.")}</p> : scheduleFailed ? <div className="weekend-empty" role="status"><p>{translatePage("Сведения об этапе загружены, но расписание сейчас недоступно.")}</p><button type="button" className="weekend-secondary" onClick={retry}>{translatePage("Повторить загрузку")}</button></div> : !sessions.length ? <p className="weekend-empty">{translatePage("Расписание пока не опубликовано.")}</p> : <ol className="weekend-timetable">
        {sessions.map((session, index) => {
          const timestamp = sessionStart(session);
          const date = timestamp !== null ? new Date(timestamp) : null;
          const target = weekendSession(session.name);
          const resultLink = !race.is_cancelled && date && timestamp! <= now && target && race.season && race.round
            ? weekendSessionLink(race.season, race.round, session.name) : null;
          const content = <>
            <span className="weekend-session-day">{date ? <><strong>{date.toLocaleDateString(interfaceLocale, { timeZone: timezone, day: 'numeric' })}</strong><span>{date.toLocaleDateString(interfaceLocale, { timeZone: timezone, weekday: 'short', month: 'short' })}</span></> : translatePage("Дата уточняется")}</span>
            <span className="weekend-session-name">{translatePage(session.name)}<span className="weekend-session-start">{date ? <time dateTime={session.utc_iso}>{date.toLocaleTimeString(interfaceLocale, { timeZone: timezone, hour: '2-digit', minute: '2-digit' })}</time> : translatePage("Время уточняется")}</span>{session === next && <small>{translatePage("Следующая сессия")}</small>}</span>
            {resultLink && <span className="weekend-session-result">{translatePage("Результаты ")}<span aria-hidden="true">›</span></span>}
          </>;
          return <li key={`${session.name}:${session.utc_iso || index}`} className={session === next ? 'is-next' : undefined}>
            {resultLink ? <Link to={resultLink} className="weekend-session-row" aria-label={translatePage("{{0}}: результаты", [(session.name)])}>{content}</Link> : <div className="weekend-session-row">{content}</div>}
          </li>;
        })}
      </ol>}
    </section>
  </main>;
}

export default function NextRacePage() {
  const { t: translatePage } = usePageLanguage();
  const [params] = useSearchParams();
  const selection = stageSelection(params.get('season'), params.get('round'));
  if (selection.kind === 'invalid') return <main className="weekend-page"><WeekendHeading /><WeekendStatus title={translatePage("Этап не найден")} message={translatePage("В ссылке указан некорректный сезон или номер этапа. Выберите этап в календаре.")} /></main>;
  return <WeekendContent key={selection.kind === 'selected' ? `${selection.season}:${selection.round}` : 'next'} selection={selection} />;
}
