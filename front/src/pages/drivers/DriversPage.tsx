import { DriverTitles } from '../../components/DriverTitles';
import { useDriverTitles } from '../../helpers/useDriverTitles';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { ChampionshipBackdrop } from '../../components/ChampionshipBackdrop';
import { useChampionshipTitle } from '../../helpers/useChampionshipTitle';
import { useState, useEffect, useCallback, useRef } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { DriverPortrait } from '../../components/DriverPortrait';
import { YearSelect } from '../../components/YearSelect';
import { PageFeedback } from '../../components/PageFeedback';
import { apiRequest } from '../../helpers/api';
import { homeTeamIdentity } from '../index/team-identity';
import '../index/home-team-colors.css';
import '../../assets/entrant-highlight.css';
import './drivers.css';

import { useSeasonYears } from '../../helpers/useSeasonYears';
const numberFormat = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });

type Driver = {
  position: number | null;
  name: string;
  code: string;
  points: number | null;
  is_favorite?: boolean;
  number?: string;
  constructorId?: string;
  constructorName?: string;
  driverId?: string;
  imageUrl?: string;
};
type DriversResponse = { round?: number | null; drivers?: Driver[] };
type RaceResultsResponse = { results?: { code?: string; points?: number }[] };

function driverLink(driver: Driver, year: number) {
  const params = new URLSearchParams({ code: driver.code, season: String(year) });
  if (driver.driverId) params.set('driverId', driver.driverId);
  return `/driver-details?${params}`;
}

function hasPoints(points: number | null): points is number {
  return points !== null && Number.isFinite(points);
}

function formatPoints(points: number | null) {
  return hasPoints(points) ? numberFormat.format(points) : '—';
}

function gapToLeader(driver: Driver, leader: Driver | null) {
  return leader && hasPoints(driver.points) && hasPoints(leader.points)
    ? Math.max(0, leader.points - driver.points) : null;
}

function DriversPage() {
  const { titles } = useDriverTitles();
  const { t: translatePage } = usePageLanguage();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedYear = Number(searchParams.get('year'));
  const years = useSeasonYears();
  const currentRealYear = years?.current ?? new Date().getUTCFullYear();
  const latest = years?.latest ?? currentRealYear + Number(requestedYear === currentRealYear + 1);
  const year = Number.isInteger(requestedYear) && requestedYear >= 1950 && requestedYear <= latest
    ? requestedYear : currentRealYear;
  const [drivers, setDrivers] = useState<Driver[]>([]);
  const [titleRound, setTitleRound] = useState<number | null>(null);
  const [loadedYear, setLoadedYear] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [racePoints, setRacePoints] = useState<{ year: number; byCode: Record<string, number> } | null>(null);
  const standingsRequest = useRef(0);
  const cancelStandingsRequest = useCallback(() => { standingsRequest.current++; }, []);

  const loadDrivers = useCallback(async (season: number) => {
    const request = ++standingsRequest.current;
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<DriversResponse>('/api/drivers', { season });
      if (request !== standingsRequest.current) return;
      setDrivers(data.drivers || []);
      setTitleRound(Number.isInteger(data.round) && Number(data.round) > 0 ? Number(data.round) : null);
    } catch (e) {
      if (request !== standingsRequest.current) return;
      setDrivers([]);
      setError(e instanceof Error ? e.message : 'Не удалось загрузить зачёт');
    } finally {
      if (request === standingsRequest.current) {
        setLoadedYear(season);
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadDrivers(year);
    return cancelStandingsRequest;
  }, [year, loadDrivers, cancelStandingsRequest]);

  useEffect(() => {
    let cancelled = false;
    async function loadLastRacePoints() {
      try {
        const response = await apiRequest<RaceResultsResponse>('/api/race-results', { season: year });
        if (cancelled) return;
        const byCode: Record<string, number> = {};
        for (const row of response.results || []) {
          const code = (row.code || '').toUpperCase();
          if (code && row.points != null && Number.isFinite(Number(row.points))) byCode[code] = Number(row.points);
        }
        setRacePoints({ year, byCode });
      } catch {
        if (!cancelled) setRacePoints(null);
      }
    }
    void loadLastRacePoints();
    return () => { cancelled = true; };
  }, [year]);

  const updateYear = (value: number) => {
    const next = new URLSearchParams(searchParams);
    if (value === currentRealYear) next.delete('year'); else next.set('year', String(value));
    setSearchParams(next, { replace: true });
  };
  const isChampion = useChampionshipTitle(year, loadedYear === year && !loading && !error ? titleRound : null, 'drivers');
  const isLoading = loading || loadedYear !== year;
  const hasData = !isLoading && !error && drivers.length > 0;
  const preseason = hasData && !titleRound;
  const leader = hasData && !preseason ? drivers[0] : null;
  const championCode = leader && isChampion(leader.code, leader.points) ? leader.code : null;
  const second = hasData ? drivers[1] : null;
  const contenders = leader ? drivers.slice(0, 3) : [];
  const lastRacePoints = racePoints?.year === year ? racePoints.byCode : {};

  return (
    <div className="drivers-page">
      <header className={`drivers-heading${leader || isLoading ? ' drivers-heading--with-leader' : ''}`}>
        <div className="drivers-heading-copy">
          <h1>{translatePage("Пилоты")}</h1>
          <p>{translatePage("Личный зачёт Формулы-1. От первой гонки до титула.")}</p>
          <div className="drivers-tools">
            <YearSelect value={year} onChange={updateYear} minYear={1950} maxYear={latest}
              showCurrentYearBtn={year !== currentRealYear} ariaLabel={translatePage("Сезон личного зачёта")} />
            <Link className="drivers-history" to="/history?kind=drivers">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="M3 11a9 9 0 1 1 2.7 7.4M3 4v7h7m2-4v5l3 2" strokeLinecap="round" strokeLinejoin="round" /></svg>{translatePage("История сезонов")}</Link>
          </div>
        </div>
        {isLoading && <div className="drivers-contenders" aria-hidden="true">
          {[0, 1, 2].map(index => <div key={index} className={`drivers-leader drivers-placeholder${index > 0 ? ' drivers-leader--secondary' : ''}`}>
            <span className="entrant-portrait" />
          </div>)}
        </div>}
        {leader && <div className="drivers-contenders" data-count={contenders.length}>
          {contenders.map((driver, index) => {
            const isLeader = index === 0;
            const comparedDriver = isLeader ? second : driver;
            const gap = comparedDriver ? gapToLeader(comparedDriver, leader) : null;
            const caption = isLeader
              ? driver.code === championCode ? `Чемпион мира ${year}` : `Лидер сезона ${year}`
              : `${driver.position}-е место`;
            let gapLabel: string | null = null;
            if (gap !== null) {
              if (isLeader && second) gapLabel = gap === 0
                ? `Поровну очков с ${second.code || second.name}` : `+${numberFormat.format(gap)} очк. к ${second.code || second.name}`;
              else gapLabel = gap === 0 ? 'Наравне с лидером' : `−${numberFormat.format(gap)} очк. от лидера`;
            }
            return <Link key={driver.driverId || driver.code || driver.name}
              className={`drivers-leader entrant-highlight${index > 0 ? ' drivers-leader--secondary' : ''}${driver.code === championCode ? ' drivers-champion' : ''}`}
              to={driverLink(driver, year)} data-team={homeTeamIdentity(driver.constructorId || '', driver.constructorName || '')}>
              {driver.code === championCode && <ChampionshipBackdrop />}
              <div className="drivers-leader-copy">
                <h2>{driver.name}</h2>
                <p>{translatePage(caption)}</p>
                <strong>{formatPoints(driver.points)} <span>{translatePage("очк.")}</span></strong>
                {gapLabel && <small>{gapLabel}</small>}
              </div>
              <DriverPortrait key={`leader:${year}:${driver.code}`} code={driver.code} name={driver.name} season={year} src={driver.imageUrl} />
            </Link>;
          })}
        </div>}
      </header>

      <section className="drivers-classification" aria-labelledby="drivers-standings-title" aria-busy={isLoading}>
        <div className="drivers-list-heading">
          <h2 id="drivers-standings-title">{translatePage(preseason ? "Состав сезона " : "Личный зачёт ")}<span>{year}</span></h2>
          <Link className="drivers-team-link" to={`/constructors?year=${year}`}>{translatePage("Зачёт команд")}<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="m9 5 7 7-7 7" strokeLinecap="round" strokeLinejoin="round" /></svg>
          </Link>
        </div>
        {isLoading && <div className="drivers-state drivers-state--loading" role="status"><div className="spinner" aria-hidden="true" /><p>{translatePage("Загрузка пилотов…")}</p></div>}
        {!isLoading && error && <PageFeedback message={translatePage(error)} retry={() => void loadDrivers(year)} />}
        {!isLoading && !error && drivers.length === 0 && <div className="drivers-state" role="status">
          <h3>{year >= currentRealYear ? translatePage("Сезон ещё не начался") : translatePage("Нет данных за этот сезон")}</h3>
          <p>{year >= currentRealYear ? translatePage("После первой гонки здесь появятся пилоты и очки.") : translatePage("Информация за {{0}} год отсутствует. Выберите другой сезон.", [(year)])}</p>
        </div>}
        {hasData && <>
          {preseason ? <ul className="season-roster">
            {drivers.map(driver => <li key={driver.driverId || driver.name}><Link to={driverLink(driver, year)}><strong>{driver.name}</strong><span>{driver.constructorName}</span></Link></li>)}
          </ul> : <>
          <div className="drivers-columns" aria-hidden="true"><span>{translatePage("Место")}</span><span>{translatePage("Пилот / команда")}</span><span className="drivers-columns-comparison"><span>{translatePage("Соотношение очков")}</span><span>{translatePage("Отставание")}</span></span><span>{translatePage("Последняя гонка")}</span><span>{translatePage("Очки")}</span></div>
          <ol className="drivers-list" aria-label={translatePage("Личный зачёт пилотов {{0}}", [(year)])}>
            {drivers.map(driver => {
              const earned = lastRacePoints[(driver.code || '').toUpperCase()];
              const gap = gapToLeader(driver, leader);
              const share = leader && hasPoints(leader.points) && leader.points > 0 && hasPoints(driver.points)
                ? Math.max(0, Math.min(100, driver.points / leader.points * 100)) : null;
              return <li key={driver.driverId || driver.code || driver.name}>
                <Link className={`drivers-entry entrant-highlight${driver.code === championCode ? ' drivers-champion' : ''}`} to={driverLink(driver, year)}
                  data-team={homeTeamIdentity(driver.constructorId || '', driver.constructorName || '')}>
                  {driver.code === championCode && <><ChampionshipBackdrop /><span className="drivers-sr">{translatePage("Чемпион мира ")}{year}. </span></>}
                  <span className="drivers-position"><span className="drivers-sr">{translatePage("Место ")}</span>{driver.position}</span>
                  <div className="drivers-identity">
                    <DriverPortrait compact code={driver.code} name={driver.name} season={year} />
                    <div className="drivers-name-team">
                      <span className="drivers-name">{driver.name}{driver.is_favorite && <svg className="drivers-favorite" width="16" height="16" viewBox="0 0 24 24" fill="currentColor" role="img" aria-label={translatePage("Избранный пилот")}><path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9Z" /></svg>}</span>
                      <span className="drivers-team">{driver.constructorName || translatePage("Команда не указана")}</span>
                      <span className="drivers-number-code"><DriverTitles compact years={titles[driver.driverId || ""]?.years} season={year} />{driver.number && <span>#{driver.number}</span>}{driver.code && <span>{driver.code}</span>}</span>
                    </div>
                  </div>
                  <span className="drivers-comparison">
                    <span className="drivers-points-track" aria-hidden="true">
                      {share !== null && <span className="drivers-points-fill" style={{ width: `${share}%` }} />}
                    </span>
                    <span className="drivers-gap">{driver === leader ? translatePage("Лидер") : <>
                      <span className="drivers-sr">{translatePage("Отставание от лидера: ")}</span>{gap === null ? '—' : gap === 0 ? '0' : `−${numberFormat.format(gap)}`}<span className="drivers-sr">{translatePage(" очков")}</span>
                    </>}</span>
                  </span>
                  <span className="drivers-race-points"><span className="drivers-sr">{translatePage("Последняя гонка: ")}</span>{earned == null ? '—' : `+${numberFormat.format(earned)}`}<span className="drivers-race-label" aria-hidden="true">{earned == null ? translatePage("Нет данных") : translatePage("за гонку")}</span></span>
                  <span className="drivers-season-points"><strong>{formatPoints(driver.points)}</strong><span className="drivers-sr">{translatePage(" очков за сезон")}</span></span>
                </Link>
              </li>;
            })}
          </ol></>}
          <p className="drivers-footnote">{translatePage("Очки разных эпох начислялись по разным правилам. В истории сезонов можно сравнить итоговые места.")}</p>
        </>}
      </section>
    </div>
  );
}

export default DriversPage;
