import { useLanguage as usePageLanguage } from '../../helpers/language';
import { ChampionshipBackdrop } from '../../components/ChampionshipBackdrop';
import { useChampionshipTitle } from '../../helpers/useChampionshipTitle';
import { useState, useEffect, useCallback, useRef } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { YearSelect } from '../../components/YearSelect';
import { PageFeedback } from '../../components/PageFeedback';
import { apiRequest } from '../../helpers/api';
import { teamLogoBounds as logoBounds } from '../../helpers/teamLogoBounds';
import { teamLogoUrl, carImageUrl } from '../../helpers/f1Assets';
import { homeTeamIdentity } from '../index/team-identity';
import { spotlightTeamMedia } from '../index/spotlight-team-media';
import '../index/home-team-colors.css';
import '../../assets/entrant-highlight.css';
import './constructors.css';

import { useSeasonYears } from '../../helpers/useSeasonYears';
const minConstructorYear = 1958;
const numberFormat = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });
type Constructor = { position: number | null; name: string; points: number | null; is_favorite?: boolean; constructorId?: string };
type ConstructorsResponse = { round?: number | null; constructors?: Constructor[] };
function hasPoints(points: number | null): points is number {
  return typeof points === 'number' && Number.isFinite(points);
}
function formatPoints(points: number | null) {
  return hasPoints(points) ? numberFormat.format(points) : '—';
}
function gapToLeader(team: Constructor, leader: Constructor | null) {
  return leader && hasPoints(team.points) && hasPoints(leader.points)
    ? Math.max(0, leader.points - team.points) : null;
}
function teamLink(team: Constructor, season: number) {
  return `/constructor-details?${new URLSearchParams({ constructorId: team.constructorId || team.name, season: String(season) })}`;
}

function TeamImage({ sources, className, fallback, width = 640, height = 180, bounds }: { sources: string[]; className: string; fallback?: string; width?: number; height?: number; bounds?: readonly [number, number, number, number] }) {
  const [index, setIndex] = useState(0);
  if (index >= sources.length) return fallback ? <span className="constructors-monogram" aria-hidden="true">{fallback}</span> : null;
  const image = <img src={sources[index]} className={className} alt="" width={width} height={height} decoding="async" onError={() => setIndex(value => value + 1)} />;
  if (index !== 0 || !bounds) return image;
  const [left, top, right, bottom] = bounds;
  const markWidth = right - left, markHeight = bottom - top;
  const round = Math.abs(markWidth / markHeight - 1) < .1;
  const scale = Math.min((round ? 28 : 34) / markWidth, (round ? 28 : 30) / markHeight);
  return <span className="constructors-logo-art" style={{ width: `${markWidth * scale / 16}rem`, height: `${markHeight * scale / 16}rem` }}>
    <span style={{ position: 'absolute', width: `${width / markWidth * 100}%`, height: `${height / markHeight * 100}%`, left: `${-left / markWidth * 100}%`, top: `${-top / markHeight * 100}%` }}>{image}</span>
  </span>;
}

function ConstructorsPage() {
  const { t: translatePage } = usePageLanguage();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedYear = Number(searchParams.get('year'));
  const years = useSeasonYears();
  const currentRealYear = years?.current ?? new Date().getUTCFullYear();
  const latest = years?.latest ?? currentRealYear + Number(requestedYear === currentRealYear + 1);
  const year = Number.isInteger(requestedYear) && requestedYear >= minConstructorYear && requestedYear <= latest ? requestedYear : currentRealYear;
  const [teams, setTeams] = useState<Constructor[]>([]);
  const [titleRound, setTitleRound] = useState<number | null>(null);
  const [loadedYear, setLoadedYear] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const standingsRequest = useRef(0);
  const cancelStandingsRequest = useCallback(() => { standingsRequest.current++; }, []);

  const loadTeams = useCallback(async (season: number) => {
    const request = ++standingsRequest.current;
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<ConstructorsResponse>('/api/constructors', { season });
      if (request !== standingsRequest.current) return;
      setTeams(data.constructors || []);
      setTitleRound(Number.isInteger(data.round) && Number(data.round) > 0 ? Number(data.round) : null);
    } catch (e) {
      if (request !== standingsRequest.current) return;
      setTeams([]);
      setError(e instanceof Error ? e.message : 'Не удалось загрузить зачёт');
    } finally {
      if (request === standingsRequest.current) {
        setLoadedYear(season);
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadTeams(year);
    return cancelStandingsRequest;
  }, [year, loadTeams, cancelStandingsRequest]);

  const updateYear = (value: number) => {
    const next = new URLSearchParams(searchParams);
    if (value === currentRealYear) next.delete('year'); else next.set('year', String(value));
    setSearchParams(next, { replace: true });
  };
  const isChampion = useChampionshipTitle(year, loadedYear === year && !loading && !error ? titleRound : null, 'constructors');
  const isLoading = loading || loadedYear !== year;
  const hasData = !isLoading && !error && teams.length > 0;
  const preseason = hasData && !titleRound;
  const leader = hasData && !preseason ? teams[0] : null;
  const second = hasData ? teams[1] : null;
  const gap = second ? gapToLeader(second, leader) : null;
  const leaderMedia = leader ? spotlightTeamMedia(leader.constructorId || '', leader.name, year) : null;

  return <div className="constructors-page">
    <header className={`constructors-heading${leader ? ' constructors-heading--with-leader' : ''}`}>
      <div className="constructors-heading-copy">
        <h1>{translatePage("Команды")}</h1>
        <p>{translatePage("Кубок конструкторов Формулы-1. Два пилота — один результат.")}</p>
        <div className="constructors-tools">
          <YearSelect value={year} onChange={updateYear} minYear={minConstructorYear} maxYear={latest}
            showCurrentYearBtn={year !== currentRealYear} ariaLabel={translatePage("Сезон Кубка конструкторов")} />
          <Link className="constructors-history" to="/history?kind=constructors" aria-label={translatePage("Сравнить команды по сезонам")} title={translatePage("Сравнить команды по сезонам")}>
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="M4 4v16h16M7 14l4-5 4 3 5-6" strokeLinecap="round" strokeLinejoin="round" /></svg>
            <span>{translatePage("Сравнить команды по сезонам")}</span>
          </Link>
        </div>
      </div>
      {leader && <Link className="constructors-leader entrant-highlight" to={teamLink(leader, year)} data-team={homeTeamIdentity(leader.constructorId || '', leader.name)}>
        {isChampion(leader.constructorId || '', leader.points) && <ChampionshipBackdrop />}
        <div className="constructors-leader-copy">
          <h2>{leader.name}</h2>
          <p>{isChampion(leader.constructorId || '', leader.points) ? translatePage("Обладатель Кубка конструкторов") : translatePage("Лидер зачёта")} {year}</p>
          <strong>{formatPoints(leader.points)} <span>{translatePage("очк.")}</span></strong>
          {second && gap !== null && <small>{gap === 0 ? translatePage("Поровну очков с {{0}}", [(second.name)]) : translatePage("+{{0}} очк. к {{1}}", [(numberFormat.format(gap)), (second.name)])}</small>}
        </div>
        <div className="constructors-leader-car" aria-hidden="true">
          <TeamImage key={`${year}:${leader.name}`} className="constructors-car-image" sources={[...(leaderMedia?.car || []), carImageUrl(leader.name, year)]} />
        </div>
      </Link>}
    </header>
    <section className="constructors-classification" aria-labelledby="constructors-standings-title" aria-busy={isLoading}>
      <div className="constructors-list-heading">
        <h2 id="constructors-standings-title">{translatePage(preseason ? "Состав сезона " : "Кубок конструкторов ")}<span>{year}</span></h2>
        <Link className="constructors-driver-link" to={`/drivers?year=${year}`}>{translatePage("Зачёт пилотов")}<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true"><path d="m9 5 7 7-7 7" strokeLinecap="round" strokeLinejoin="round" /></svg>
        </Link>
      </div>
      {isLoading && <div className="constructors-state" role="status"><div className="spinner" aria-hidden="true" /><p>{translatePage("Загрузка команд…")}</p></div>}
      {!isLoading && error && <PageFeedback message={translatePage(error)} retry={() => void loadTeams(year)} />}
      {!isLoading && !error && teams.length === 0 && <div className="constructors-state" role="status">
        <h3>{year >= currentRealYear ? translatePage("Сезон ещё не начался") : translatePage("Нет данных за этот сезон")}</h3>
        <p>{year >= currentRealYear ? translatePage("После первой гонки здесь появятся команды и очки.") : translatePage("Информация за {{0}} год отсутствует. Выберите другой сезон.", [(year)])}</p>
      </div>}
      {hasData && <>
        {preseason ? <ul className="season-roster">
            {teams.map(team => <li key={team.constructorId || team.name}><Link to={teamLink(team, year)}><strong>{team.name}</strong><span>{team.is_favorite && "★"}</span></Link></li>)}
          </ul> : <>
          <div className="constructors-columns" aria-hidden="true"><span>{translatePage("Место")}</span><span>{translatePage("Команда")}</span><span className="constructors-columns-comparison">{translatePage("Соотношение очков")}</span><span>{translatePage("От лидера")}</span><span>{translatePage("Очки")}</span></div>
        <ol className="constructors-list" aria-label={translatePage("Кубок конструкторов {{0}}", [(year)])}>
          {teams.map(team => {
            const media = spotlightTeamMedia(team.constructorId || '', team.name, year);
            const pointsGap = gapToLeader(team, leader);
            const share = leader && hasPoints(leader.points) && leader.points > 0 && hasPoints(team.points)
              ? Math.max(0, Math.min(100, team.points / leader.points * 100)) : null;
            return <li key={team.constructorId || team.name}>
              <Link className="constructors-entry entrant-highlight" to={teamLink(team, year)} data-team={homeTeamIdentity(team.constructorId || '', team.name)}>
                {isChampion(team.constructorId || '', team.points) && <><ChampionshipBackdrop /><span className="constructors-sr">{translatePage("Обладатель Кубка конструкторов ")}{year}. </span></>}
                <span className="constructors-position"><span className="constructors-sr">{translatePage("Место ")}</span>{team.position}</span>
                <div className="constructors-identity">
                  <span className="constructors-logo" aria-hidden="true"><TeamImage key={`${year}:${team.name}`} sources={[...media.logo, teamLogoUrl(team.constructorId || '', team.name, year)]} className="constructors-logo-image" fallback={team.name.slice(0, 3)} width={480} height={480} bounds={year === 2026 && media.logo.length ? logoBounds[homeTeamIdentity(team.constructorId || '', team.name)] : undefined} /></span>
                  <span className="constructors-name">{team.name}{team.is_favorite && <svg className="constructors-favorite" width="16" height="16" viewBox="0 0 24 24" fill="currentColor" role="img" aria-label={translatePage("Избранная команда")}><path d="m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9Z" /></svg>}</span>
                </div>
                <span className="constructors-comparison" aria-hidden="true">
                  <span className="constructors-points-track">{share !== null && <span className="constructors-points-fill" style={{ width: `${share}%` }} />}</span>
                </span>
                <div className="constructors-score">
                  <span className="constructors-points"><strong>{formatPoints(team.points)}</strong><span className="constructors-sr">{translatePage(" очков за сезон")}</span></span>
                  <span className="constructors-gap">{team === leader ? translatePage("Лидер") : <><span className="constructors-sr">{translatePage("От лидера: ")}</span>{pointsGap === null ? '—' : pointsGap === 0 ? '0' : `−${numberFormat.format(pointsGap)}`}<span className="constructors-gap-label" aria-hidden="true">{translatePage(" от лидера")}</span></>}</span>
                </div>
              </Link>
            </li>;
          })}
        </ol></>}
      </>}
    </section>
  </div>;
}
export default ConstructorsPage;
