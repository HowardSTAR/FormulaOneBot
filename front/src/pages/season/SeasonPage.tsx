import { TablePosition } from '../../components/TablePosition';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { optionalNumber, timezoneName } from '../../helpers/presentation';
import { useState, useEffect, useCallback, useMemo, useRef, useLayoutEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { DetailedTrackMap } from '../../components/DetailedTrackMap';
import { AnimatedTrackMap } from "../../components/AnimatedTrackMap";
import { BackButton } from "../../components/BackButton";
import { YearSelect } from "../../components/YearSelect";
import { apiRequest } from "../../helpers/api";
import { useHeroData } from '../../context/useHeroData';
import { useSeasonYears } from '../../helpers/useSeasonYears';
import { getCircuitInsightsRu } from "../../assets/circuitInsightsRu";
import { visibleInterval } from "../../helpers/visibleInterval";
import { PageFeedback } from '../../components/PageFeedback';
import { GlossaryText } from '../../components/GlossaryText';
import { calendarState as getCalendarState, calendarStatusLabel, filteredCalendar, isCompletedStatus,
  parseRaceTime, readCalendarQuery, selectedCalendarRace, raceDateParts, raceSessions, calendarResultsLink, calendarWeekendLink } from '../../helpers/seasonCalendar';
import type { CalendarRace as Race, CalendarFilter } from '../../helpers/seasonCalendar';
import { GlassSwitch } from '../index/GlassSwitch';
import { RaceFlagBackdrop } from '../../components/RaceFlagBackdrop';
import '../index/home-controls.css';
import './season.css';

type SeasonResponse = { season: number; races?: Race[]; synced_at?: string | null; verified?: string };
type RaceResult = {
  position: number;
  code: string;
  name: string;
  team: string;
  points: number;
};
type RaceResultsResponse = {
  season?: number;
  round?: number | null;
  results?: RaceResult[];
  data_incomplete?: boolean;
};
type PodiumState = {
  loading: boolean;
  error: string | null;
  results: RaceResult[];
};
const RACE_RESULTS_MIN_AGE_MS = 2 * 60 * 60 * 1000;

function SeasonPage() {
  const { t: translatePage, locale: interfaceLocale } = usePageLanguage();
  const [searchParams, setSearchParams] = useSearchParams();
  const years = useSeasonYears();
  const ready = years !== null;
  const currentRealYear = years?.current ?? new Date().getUTCFullYear();
  const latest = years?.latest ?? currentRealYear;
  const {year, round: selectedRound, filter} = readCalendarQuery(searchParams, latest);
  const [sync, setSync] = useState<Pick<SeasonResponse, 'synced_at' | 'verified'>>({});
  const calendarRequest = useRef(0);
  const [races, setRaces] = useState<Race[]>([]);
  const [loadedYear, setLoadedYear] = useState<number | null>(null);
  const { userTz } = useHeroData();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [emptyMessage, setEmptyMessage] = useState<string | null>(null);
  const selectedHeading = useRef<HTMLHeadingElement>(null);
  const focusRound = useRef<number | null>(null);
  const [calendarNowMs, setCalendarNowMs] = useState(() => Date.now());
  const [latestReadyRound, setLatestReadyRound] = useState<number | null>(null);
  const [podiums, setPodiums] = useState<Record<number, PodiumState>>({});
  const activeRaces = loadedYear === year ? races : [];
  const isLoading = loading || loadedYear !== year;
  const filterParams = (value: CalendarFilter) => {
    const next = new URLSearchParams(searchParams);
    next.set('year', String(year));
    next.set('filter', value);
    if (!filteredCalendar(activeRaces, calendarState.statusByRound, value).some(race => race.round === selectedRound)) next.delete('round');
    return next;
  };
  const setFilter = (value: CalendarFilter) => setSearchParams(filterParams(value), { replace: true });

  const loadCalendar = useCallback(async (season: number, background = false) => {
    const request = ++calendarRequest.current;
    if (!background) {
      setLoading(true);
      setError(null);
      setEmptyMessage(null);
      setLatestReadyRound(null);
      setPodiums({});
    }
    try {
      const data = await apiRequest<SeasonResponse>("/api/season", { season });
      if (request !== calendarRequest.current) return;
      if (data.season !== season) throw new Error('Расписание не найдено');
      if (background && !data.races?.length) return;
      setSync({ synced_at: data.synced_at, verified: data.verified });
      setError(null);
      setEmptyMessage(null);
      if (!data.races || data.races.length === 0) {
        setRaces([]);
        setEmptyMessage("Расписание не найдено");
      } else {
        const loadedRaces = [...data.races].sort((a, b) => a.round - b.round);
        setRaces(loadedRaces);
      }
    } catch (e) {
      if (request !== calendarRequest.current) return;
      if (background) return;
      console.error(e);
      setError(e instanceof Error ? e.message : "Ошибка загрузки");
      setRaces([]);
    } finally {
      if (request === calendarRequest.current) { setLoadedYear(season); setLoading(false); }
    }
  }, []);

  useEffect(() => {
    if (!ready) return;
    void loadCalendar(year);
    const stop = visibleInterval(() => void loadCalendar(year, true), 300000);
    return () => { stop(); calendarRequest.current += 1; };
  }, [year, ready, loadCalendar]);

  const updateYear = useCallback((y: number) => {
    setPodiums({});
    setSearchParams(y === latest ? {} : { year: String(y) }, { replace: true });
  }, [latest, setSearchParams]);

  useEffect(() => {
    if (year !== currentRealYear || loadedYear !== year || races.length === 0) {
      setLatestReadyRound(null);
      return;
    }

    let cancelled = false;
    const refreshStatus = async () => {
      const nowMs = Date.now();
      if (cancelled) return;
      setCalendarNowMs(nowMs);
      const latestRaceStarted = [...races]
        .reverse()
        .find((race) => {
          const raceStart = parseRaceTime(race.race_start_utc);
          return !race.is_cancelled && raceStart !== null && raceStart <= nowMs;
        });

      if (!latestRaceStarted) {
        if (!cancelled) setLatestReadyRound(null);
        return;
      }

      const raceStart = parseRaceTime(latestRaceStarted.race_start_utc);
      if (raceStart === null || nowMs - raceStart < RACE_RESULTS_MIN_AGE_MS || nowMs - raceStart > 24 * 60 * 60 * 1000) {
        if (!cancelled) setLatestReadyRound(null);
        return;
      }

      try {
        const response = await apiRequest<RaceResultsResponse>("/api/race-results", {
          season: year,
          round: latestRaceStarted.round,
        });
        if (cancelled) return;
        const ready =
          response.round === latestRaceStarted.round &&
          (response.season == null || response.season === year) &&
          (response.results?.length || 0) >= 10 &&
          !response.data_incomplete;
        setLatestReadyRound(ready ? latestRaceStarted.round : null);
      } catch {
        // Сохраняем прошлое подтверждённое состояние и повторяем проверку через минуту.
      }
    };

    void refreshStatus();
    const stop = visibleInterval(() => void refreshStatus(), 60_000);
    return () => {
      cancelled = true;
      stop();
    };
  }, [races, year, loadedYear, currentRealYear]);

  useEffect(() => visibleInterval(() => setCalendarNowMs(Date.now()), 60_000), []);

  const handleYearChange = (y: number) => {
    if (y >= 1950 && y <= latest) updateYear(y);
  };

  const calendarState = useMemo(() => getCalendarState(loadedYear === year ? races : [], year, calendarNowMs, latestReadyRound), [calendarNowMs, latestReadyRound, races, year, loadedYear]);
  const visibleRaces = filteredCalendar(activeRaces, calendarState.statusByRound, filter);
  const selectedRace = selectedCalendarRace(visibleRaces, selectedRound, filter, calendarState.statusByRound);
  const selectedStatus = selectedRace ? calendarState.statusByRound.get(selectedRace.round) : undefined;
  const completedRacesCount = filteredCalendar(activeRaces, calendarState.statusByRound, 'past').length;
  const upcomingRacesCount = filteredCalendar(activeRaces, calendarState.statusByRound, 'upcoming').length;
  const selectedInsights = selectedRace
    ? getCircuitInsightsRu({
        season: year,
        eventName: selectedRace.event_name,
        country: selectedRace.country ?? "",
        location: selectedRace.location,
        eventFormat: selectedRace.sprint_start_utc ? 'Со спринтом' : 'Стандартный',
        sessionsCount: raceSessions(selectedRace).filter(session => session.iso).length,
      })
    : null;

  const selectedDateLabel = selectedRace ? raceDateParts(selectedRace, userTz, interfaceLocale).label : '—';
  const selectedResultsHref = selectedRace && (isCompletedStatus(selectedStatus) || selectedStatus === 'weekend' || selectedStatus === 'live')
    ? calendarResultsLink(selectedRace, year) : null;
  const formatSessionTime = (iso?: string | null): string => iso ? new Date(iso).toLocaleString(interfaceLocale, {
    timeZone: userTz, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  }) : '—';
  const loadPodium = useCallback(async (round: number) => {
    const request = calendarRequest.current;
    if (podiums[round]?.loading || podiums[round]?.results.length) return;
    setPodiums((current) => ({
      ...current,
      [round]: { loading: true, error: null, results: [] },
    }));
    try {
      const response = await apiRequest<RaceResultsResponse>("/api/race-results", {
        season: year,
        round,
      });
      if (request !== calendarRequest.current) return;
      if (response.round !== round || (response.season != null && response.season !== year)) throw new Error('Источник вернул другой этап. Повторите загрузку.');
      const results = (response.data_incomplete ? [] : response.results || [])
        .filter((result) => result.position >= 1 && result.position <= 3)
        .sort((a, b) => a.position - b.position)
        .slice(0, 3);
      setPodiums((current) => ({
        ...current,
        [round]: {
          loading: false,
          error: results.length ? null : "Результаты этапа ещё обрабатываются",
          results,
        },
      }));
    } catch (e) {
      if (request !== calendarRequest.current) return;
      setPodiums((current) => ({
        ...current,
        [round]: {
          loading: false,
          error: e instanceof Error ? e.message : "Не удалось загрузить результаты",
          results: [],
        },
      }));
    }
  }, [podiums, year]);

  useLayoutEffect(() => {
    if (focusRound.current === selectedRace?.round) {
      focusRound.current = null;
      selectedHeading.current?.focus();
    }
  }, [selectedRace?.round]);

  const selectRace = (race: Race) => {
    if (selectedRace?.round === race.round) {
      selectedHeading.current?.focus();
      return;
    }
    focusRound.current = race.round;
    setSearchParams(previous => {
      const next = new URLSearchParams(previous);
      next.set('year', String(year));
      next.set('round', String(race.round));
      return next;
    }, { replace: true });
  };
  const selectedPodium = selectedRace ? podiums[selectedRace.round] : undefined;
  const selectedSessions = selectedRace ? raceSessions(selectedRace) : [];
  const filterLabel = filter === 'upcoming' ? 'Предстоящие этапы' : filter === 'past' ? 'Прошедшие этапы' : 'Все этапы';

  return (
    <div className="season-page">
      <BackButton>← <span>{translatePage("Главное меню")}</span></BackButton>
      <header className="calendar-heading">
        <div>
          <h1>{translatePage("Календарь")}</h1>
          {!isLoading && !error && sync.synced_at && <p>{translatePage("Синхронизация")} · <time dateTime={sync.synced_at}>{formatSessionTime(sync.synced_at)}</time></p>}
          {!isLoading && !error && !sync.synced_at && sync.verified && <p>{translatePage("Проверено по FIA")} · {new Date(sync.verified).toLocaleDateString(interfaceLocale, {timeZone: 'UTC'})}</p>}
        </div>
        <div className="calendar-year">
          <YearSelect value={year} onChange={handleYearChange} minYear={1950}
            maxYear={latest} ariaLabel={translatePage("Сезон календаря")} showCurrentYearBtn={false} />
          {year !== currentRealYear && <Link className="calendar-summary-link" to={`/season?year=${currentRealYear}&filter=past`}>{translatePage("Итоги {{0}}", [currentRealYear])}</Link>}
        </div>
      </header>

      <div className="calendar-controls">
        <GlassSwitch className="calendar-filters" label={translatePage("Фильтр календаря")} selected={filter} replace
          items={([
            ['upcoming', 'Впереди', upcomingRacesCount],
            ['past', 'Прошли', completedRacesCount],
            ['all', 'Все', activeRaces.length],
          ] as const).map(([value, label, count]) => ({
            id: value, label: !isLoading && !error ? `${translatePage(label)}: ${count}` : translatePage(label),
            to: `/season?${filterParams(value)}`,
          }))} />
        {!isLoading && !error && activeRaces.length > 0 && <p className="calendar-season-total">{completedRacesCount}{translatePage(" из ")}{activeRaces.length}{translatePage(" этапов завершено")}</p>}
      </div>

      {isLoading && <section className="calendar-loading" role="status" aria-label={translatePage("Загрузка календаря {{0}}", [(year)])}>
        <p>{translatePage("Загружаем календарь ")}{year}…</p>
        <div aria-hidden="true"><span /><span /><span /></div>
      </section>}
      {error && !isLoading && <PageFeedback message={error} retry={() => void loadCalendar(year)} />}
      {!isLoading && !error && emptyMessage && <section className="calendar-empty" role="status">
        <h2>{translatePage("Расписание пока недоступно")}</h2><p>{translatePage(emptyMessage)}{translatePage(" для сезона ")}{year}.</p>
        <button type="button" className="calendar-secondary" onClick={() => void loadCalendar(year)}>{translatePage("Повторить загрузку")}</button>
      </section>}
      {!isLoading && !error && activeRaces.length > 0 && !visibleRaces.length && <section className="calendar-empty" role="status">
        <h2>{filter === 'past' ? translatePage("Все гонки ещё впереди") : translatePage("Сезон завершён")}</h2>
        <p>{translatePage("В сезоне ")}{year} {filter === 'past' ? translatePage("пока нет прошедших этапов") : translatePage("не осталось предстоящих этапов")}.</p>
        <button type="button" className="calendar-secondary" onClick={() => setFilter('all')}>{translatePage("Показать весь сезон")}</button>
      </section>}

      {!isLoading && !error && !emptyMessage && selectedRace && <div className="calendar-layout">
        <section className="calendar-overview" id="calendar-overview" aria-labelledby="calendar-selected-name">
          <article className="calendar-selected" key={`${year}-${selectedRace.round}`}>
            <div className="calendar-race-scene race-flag-scene">
              <RaceFlagBackdrop country={selectedRace.country} eventName={selectedRace.event_name} />
              <div className="calendar-race-hero">
                <div className="calendar-race-copy">
                  <h2 id="calendar-selected-name" ref={selectedHeading} tabIndex={-1}>{selectedRace.event_name}</h2>
                  <p className="calendar-venue">{[selectedRace.location, selectedRace.country].filter(Boolean).filter((part, index, parts) => parts.indexOf(part) === index).join(', ')}</p>
                  <p className="calendar-round-status">{translatePage("Этап ")}{selectedRace.round}<span className={`calendar-status calendar-status--${selectedStatus}`}>{translatePage(calendarStatusLabel[selectedStatus ?? 'unknown'])}</span></p>
                </div>
                <div className="calendar-track">
                  <DetailedTrackMap key={selectedRace.event_name+year} prefer3D triggerLabel={translatePage('Подробная схема')+' ↗'} eventName={selectedRace.event_name} location={selectedRace.location} season={year} preview={
                  <AnimatedTrackMap eventName={selectedRace.event_name} location={selectedRace.location} season={year}
                    className="calendar-track-map" svgClassName="calendar-track-svg" loadingClassName="calendar-track-loading" fitRoute />}/>
                </div>
              </div>
              <div className="calendar-race-start">
                <div><span>{translatePage("Гонка")}</span><strong>{selectedDateLabel}<span>{parseRaceTime(selectedRace.race_start_utc) !== null ? new Intl.DateTimeFormat(interfaceLocale, { timeZone: userTz, hour: '2-digit', minute: '2-digit' }).format(new Date(selectedRace.race_start_utc!)) : translatePage("Время уточняется")}</span></strong><small>{timezoneName(userTz, selectedRace.race_start_utc ? new Date(selectedRace.race_start_utc) : undefined, translatePage)}</small></div>
                <Link className="calendar-primary" to={selectedResultsHref || calendarWeekendLink(selectedRace, year)}>{translatePage(selectedResultsHref ? "Результаты" : "Открыть уик-энд")}<CalendarChevron /></Link>
              </div>
            </div>
            {selectedRace.is_cancelled ? <p className="calendar-cancelled-note">{translatePage("Этап отменён. Указанные даты сохранены для справки.")}</p> : <details className="calendar-disclosure">
              <summary><span>{translatePage("Расписание сессий")}<small>{timezoneName(userTz, selectedRace.race_start_utc ? new Date(selectedRace.race_start_utc) : undefined, translatePage)}</small></span><CalendarChevron /></summary>
              <dl className="calendar-sessions">
                {selectedSessions.map(session => <div key={session.key} className={session.key === 'race' ? 'calendar-session-race' : ''}>
                  <dt><GlossaryText>{session.label}</GlossaryText></dt>
                  <dd>{session.cancelled ? translatePage("Сессия отменена") : parseRaceTime(session.iso) === null ? translatePage("Время уточняется") : <time dateTime={session.iso!}>{formatSessionTime(session.iso)}</time>}</dd>
                </div>)}
              </dl>
            </details>}
            {selectedResultsHref && <div className="calendar-results">
              <Link className="calendar-secondary" to={calendarWeekendLink(selectedRace, year)}>{translatePage("Открыть уик-энд")}<CalendarChevron /></Link>
            </div>}
            {isCompletedStatus(selectedStatus) && <details className="calendar-disclosure calendar-podium" onToggle={event => {
              if (event.currentTarget.open) void loadPodium(selectedRace.round);
            }}>
              <summary><span>{translatePage("Подиум гонки")}</span><CalendarChevron /></summary>
              {selectedPodium?.loading && <p role="status">{translatePage("Загружаем подиум…")}</p>}
              {!selectedPodium?.loading && selectedPodium?.error && <div className="calendar-podium-error" role="status"><p>{selectedPodium.error}</p><button type="button" className="calendar-secondary" onClick={() => void loadPodium(selectedRace.round)}>{translatePage("Повторить")}</button></div>}
              {!selectedPodium?.loading && Boolean(selectedPodium?.results.length) && <ol className="calendar-podium-list">
                {selectedPodium!.results.map(result => <li key={result.position}>
                  <TablePosition place={result.position} standalone /><span><strong>{result.name}</strong><small>{result.team || translatePage("Команда не указана")}</small></span><span>{optionalNumber(result.points) ?? '—'}{translatePage(" оч.")}</span>
                </li>)}
              </ol>}
            </details>}
          </article>
          {selectedInsights && <details className="calendar-disclosure calendar-circuit-facts" key={`facts-${year}-${selectedRace.round}`}>
            <summary><span>{translatePage("О трассе")}<small>{selectedRace.location}</small></span><CalendarChevron /></summary>
            <dl className="calendar-circuit-stats">{selectedInsights.stats.map(item => <div key={item.label}><dt>{translatePage(item.label)}</dt><dd>{translatePage(item.value)}</dd></div>)}</dl>
            <div className="calendar-facts">{selectedInsights.facts.map(fact => <div key={fact.title}><h3>{translatePage(fact.title)}</h3><p>{translatePage(fact.text)}</p></div>)}</div>
          </details>}
        </section>

        <section className="calendar-race-list" aria-labelledby="calendar-list-title">
          <div className="calendar-list-heading"><h2 id="calendar-list-title">{translatePage(filterLabel)}</h2><span>{visibleRaces.length}</span></div>
          <p className="calendar-list-help">{translatePage("Выберите этап, чтобы посмотреть расписание.")}</p>
          <ol className="calendar-stages">
            {visibleRaces.map(race => {
              const status = calendarState.statusByRound.get(race.round) || 'future';
              const date = raceDateParts(race, userTz, interfaceLocale);
              const selected = selectedRace.round === race.round;
              return <li key={race.round}>
                <button type="button" className={`calendar-stage race-flag-scene${selected ? ' is-selected' : ''}`}
                  aria-label={translatePage("Выбрать этап {{0}}: {{1}}", [(race.round), (race.event_name)])} aria-pressed={selected} aria-controls="calendar-overview" onClick={() => selectRace(race)}>
                  <RaceFlagBackdrop country={race.country} eventName={race.event_name} />
                  <span className="calendar-stage-date"><strong>{date.day}</strong><span>{date.month}</span></span>
                  <span className="calendar-stage-info"><span className="calendar-stage-meta">{translatePage("Этап ")}{race.round}{race.sprint_start_utc && <span>{translatePage("Спринт")}</span>}</span><strong>{race.event_name.replace(/Grand Prix/gi, 'GP')}</strong><span className="calendar-stage-location">{race.location}</span><span className={`calendar-status calendar-status--${status}`}>{translatePage(calendarStatusLabel[status])}</span></span>
                  <CalendarChevron />
                </button>
              </li>;
            })}
          </ol>
        </section>
      </div>}
    </div>
  );
}

function CalendarChevron() {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m9 5 7 7-7 7" /></svg>;
}

export default SeasonPage;
