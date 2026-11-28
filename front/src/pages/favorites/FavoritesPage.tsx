import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useState, useEffect, useCallback, useRef } from "react";
import { useLocation } from 'react-router-dom';
import { BackButton } from "../../components/BackButton";
import { apiRequest } from "../../helpers/api";
import { hapticSelection } from "../../helpers/telegram";
import { DriverPortrait } from '../../components/DriverPortrait';
import { NationalityFlagBackdrop } from '../../components/NationalityFlagBackdrop';
import { TeamLogo } from '../../components/TeamLogo';
import { FavoriteStar } from './FavoriteStar';
import { favoriteTeamName, homeTeamIdentity } from '../index/team-identity';
import '../index/home-team-colors.css';
import './favorites.css';
import { HomeFavorites } from './HomeFavorites';

export type FavoriteDriver = { code: string; name: string; number?: string; constructorId?: string; constructorName?: string };
type Driver = FavoriteDriver;
type Team = { name: string; constructorId?: string };
type FavoritesData = { drivers: string[]; teams: string[]; home?: { drivers: string[]; teams: string[] } };

function FavoritesPage({ embedded = false }: { embedded?: boolean }) {
  const { t: translatePage } = usePageLanguage();
  const { key: locationKey, search } = useLocation();
  const requestedTab = new URLSearchParams(search).get('tab');
  const linkedTab = requestedTab === 'teams' || requestedTab === 'drivers' ? requestedTab : null;
  const [selection, setSelection] = useState<{ key: string; tab: 'drivers' | 'teams' }>();
  const tab = selection?.key === locationKey ? selection.tab : linkedTab || 'drivers';
  const panel = useRef<HTMLElement>(null);
  const focusedLink = useRef<string>(null);
  const [driversList, setDriversList] = useState<Driver[]>([]);
  const [teamNationalities, setTeamNationalities] = useState<Record<string, string>>({});
  const [teamsList, setTeamsList] = useState<Team[]>([]);
  const [userFavorites, setUserFavorites] = useState<FavoritesData>({ drivers: [], teams: [] });
  const [homeDirty, setHomeDirty] = useState(false);
  const [home, setHome] = useState<FavoritesData>();
  const [firstChoice, setFirstChoice] = useState(false);
  const [driversOutdated, setDriversOutdated] = useState(false);
  const [teamsOutdated, setTeamsOutdated] = useState(false);
  const [displayYearDrivers, setDisplayYearDrivers] = useState(0);
  const [displayYearTeams, setDisplayYearTeams] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const pendingRef = useRef(new Set<string>());
  const [pending, setPending] = useState<string[]>([]);
  const selectedCount = tab === "drivers" ? userFavorites.drivers.length : userFavorites.teams.length;
  const savedTeamNames = new Map(userFavorites.teams.map(name => [favoriteTeamName(name), name]));
  const unavailable = tab === "drivers"
    ? userFavorites.drivers.filter(code => !driversList.some(d => d.code === code))
    : userFavorites.teams.filter(name => !teamsList.some(team => favoriteTeamName(team.name) === favoriteTeamName(name)));

  const loadAllData = useCallback(async () => {
    setLoading(true);
    setError(null);
    const currentYear = new Date().getFullYear();
    try {
      const favoritesData = await apiRequest<FavoritesData>("/api/favorites");
      setUserFavorites({ drivers: favoritesData.drivers || [], teams: favoritesData.teams || [] });
      setHome(favoritesData.home);

      let driversData = await apiRequest<{ drivers?: Driver[] }>("/api/drivers", { season: currentYear });
      if (!driversData.drivers || driversData.drivers.length === 0) {
        setDisplayYearDrivers(currentYear - 1);
        driversData = await apiRequest("/api/drivers", { season: currentYear - 1 });
        setDriversOutdated(true);
      } else {
        setDisplayYearDrivers(currentYear);
        setDriversOutdated(false);
      }
      setDriversList(driversData.drivers || []);

      let teamsData = await apiRequest<{ constructors?: Team[] }>("/api/constructors", { season: currentYear });
      if (!teamsData.constructors || teamsData.constructors.length === 0) {
        setDisplayYearTeams(currentYear - 1);
        teamsData = await apiRequest("/api/constructors", { season: currentYear - 1 });
        setTeamsOutdated(true);
      } else {
        setDisplayYearTeams(currentYear);
        setTeamsOutdated(false);
      }
      setTeamsList(teamsData.constructors || []);
    } catch (e) {
      console.error(e);
      setError(e instanceof Error ? e.message : "Ошибка загрузки данных");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAllData();
  }, [loadAllData]);

  useEffect(() => {
    if (!linkedTab || loading || focusedLink.current === locationKey) return;
    focusedLink.current = locationKey;
    panel.current?.focus({ preventScroll: true });
    panel.current?.scrollIntoView({ block: 'start', behavior: 'instant' });
  }, [linkedTab, loading, locationKey]);

  useEffect(() => {
    if (tab !== "teams" || !displayYearTeams || !teamsList.length) return;
    let active = true;
    void Promise.allSettled(teamsList.filter(team => team.constructorId).map(async team => {
      const details = await apiRequest<{ nationality?: string }>('/api/constructor-details', { constructorId: team.constructorId!, season: displayYearTeams });
      return [team.name, details.nationality || ''] as const;
    })).then(results => {
      if (active) setTeamNationalities(Object.fromEntries(results.flatMap(result => result.status === 'fulfilled' ? [result.value] : [])));
    });
    return () => { active = false; };
  }, [tab, teamsList, displayYearTeams]);

  const toggleFavorite = async (kind: "drivers" | "teams", value: string) => {
    if (homeDirty && !window.confirm(translatePage("Выбор для главной не сохранён. Изменить избранное и сбросить этот выбор?"))) return;
    setHomeDirty(false);
    const key = `${kind}:${value}`;
    if (pendingRef.current.has(key)) return;
    pendingRef.current.add(key);
    setPending([...pendingRef.current]);
    hapticSelection();
    setError(null);
    const toggle = (prev: FavoritesData): FavoritesData => ({
      ...prev, [kind]: prev[kind].includes(value) ? prev[kind].filter(item => item !== value) : [...prev[kind], value],
    });
    const first = !userFavorites.drivers.length && !userFavorites.teams.length;
    setUserFavorites(toggle);
    try {
      await apiRequest(`/api/favorites/${kind === "drivers" ? "driver" : "team"}`, { id: value }, "POST");
      if (first) setFirstChoice(true);
    } catch (e) {
      setUserFavorites(toggle);
      setError(e instanceof Error ? e.message : "Не удалось сохранить выбор. Попробуйте ещё раз.");
    } finally {
      pendingRef.current.delete(key);
      setPending([...pendingRef.current]);
    }
  };

  const season = tab === "drivers" ? displayYearDrivers : displayYearTeams;
  const outdated = tab === "drivers" ? driversOutdated : teamsOutdated;
  const entries = tab === "drivers"
    ? driversList.map(driver => ({ value: driver.code, name: driver.name, code: driver.code, id: driver.constructorId, team: driver.constructorName, number: driver.number }))
    : teamsList.map(team => ({ value: savedTeamNames.get(favoriteTeamName(team.name)) ?? team.name, name: team.name, code: undefined, id: team.constructorId, team: team.name, number: undefined }));

  return (
    <div className="favorites-page">
      {!embedded && <BackButton />}
      <header className="favorites-header">
        <h1>{translatePage("Избранное")}</h1>
        <p>{translatePage("Добавьте любимых пилотов и команды. Для главной можно выбрать двух пилотов и одну команду в блоке ниже.")}</p>
      </header>
      {!loading && <HomeFavorites key={JSON.stringify([userFavorites, home])} favorites={userFavorites} initial={home} drivers={driversList} teams={teamsList} season={displayYearDrivers} teamSeason={displayYearTeams} names={Object.fromEntries(driversList.map(driver => [driver.code, driver.name]))} busy={pending.length > 0} onSaved={setHome} onDirty={setHomeDirty} />}
      {firstChoice && <p className="favorites-message" role="status">{translatePage("Избранное добавлено. На главной показываем двух пилотов и одну команду. Выбрать их можно в блоке «Кто на главной» выше; вернуться сюда — через «Настройки → Кто на главной».")}</p>}
      <section className="favorites-panel" ref={panel} tabIndex={-1} aria-label={translatePage("Выбор избранного")} aria-busy={loading}>
        <div className="favorites-controls">
          <div className="favorites-categories" role="group" aria-label={translatePage("Категория")}>
            {([['drivers', 'Пилоты'], ['teams', 'Команды']] as const).map(([value, label]) =>
              <button key={value} type="button" aria-pressed={tab === value} onClick={() => { hapticSelection(); setSelection({ key: locationKey, tab: value }); }}>{translatePage(label)}<span>{userFavorites[value].length}</span></button>
            )}
          </div>
          <p className="favorites-save-status" role="status">{pending.length ? translatePage("Сохранение…") : translatePage("Изменения сохраняются автоматически")}</p>
        </div>
        {loading && <p className="favorites-message" role="status">{translatePage("Загрузка избранного…")}</p>}
        {error && <div className="favorites-error" role="alert"><p>{translatePage(error)}</p>{!driversList.length && !teamsList.length && <button type="button" onClick={() => void loadAllData()}>{translatePage("Повторить загрузку")}</button>}</div>}
        {!loading && <>
          <div className="favorites-list-heading"><h2>{tab === 'drivers' ? translatePage("Пилоты") : translatePage("Команды")}{season > 0 && <span> · {season}</span>}</h2><p>{translatePage("Выбрано: ")}{selectedCount}</p></div>
          {outdated && <p className="favorites-message">{translatePage("Список на новый сезон ещё не утверждён. Показываем составы ")}{season}{translatePage(" года.")}</p>}
          {unavailable.length > 0 && <div className="favorites-archive"><h3>{translatePage("Из прошлых сезонов")}</h3><p>{translatePage("Эти участники тоже включены в счётчик.")}</p><div>{unavailable.map(value => <button key={value} type="button" disabled={pending.includes(`${tab}:${value}`)} data-analytics-action="favorites_toggle" onClick={() => void toggleFavorite(tab, value)}>{value}<span>{translatePage("Убрать из избранного")}</span></button>)}</div></div>}
          {!entries.length ? <p className="favorites-message">{tab === 'drivers' ? translatePage("Список пилотов пуст") : translatePage("Список команд пуст")}</p> : <div className="favorites-grid">
            {entries.map(entry => {
              const selected = userFavorites[tab].includes(entry.value);
              return <button type="button" key={`${tab}:${entry.value}`} className={`favorite-choice${entry.code ? '' : ' favorite-choice-team'}`} data-team={homeTeamIdentity(entry.id || '', entry.team || '')} aria-pressed={selected} disabled={pending.includes(`${tab}:${entry.value}`)} data-analytics-action="favorites_toggle" onClick={() => void toggleFavorite(tab, entry.value)}>
                {!entry.code && teamNationalities[entry.name] && <NationalityFlagBackdrop nationality={teamNationalities[entry.name]} />}
                <span className="favorite-art">{entry.code ? <DriverPortrait code={entry.code} name={entry.name} season={season} /> : <TeamLogo name={entry.name} id={entry.id} season={season} size={64} />}</span>
                <span className="favorite-name">{entry.number && <span className="favorite-number" aria-hidden="true">{entry.number}</span>}<strong>{entry.name}</strong>{entry.code && <small>{entry.code}</small>}</span>
                <span className="favorite-star" aria-hidden="true"><FavoriteStar selected={selected} /></span>
              </button>;
            })}
          </div>}
        </>}
      </section>
    </div>
  );
}

export default FavoritesPage;
