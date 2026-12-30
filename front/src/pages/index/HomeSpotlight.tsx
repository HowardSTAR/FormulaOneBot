import { resultLink, type LatestResult } from './latestResult';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useLanguage } from '../../helpers/language';
import { useEffect, useLayoutEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useHeroData } from '../../context/useHeroData';
import { useAuthState } from '../../helpers/auth';
import { apiAssetUrl } from '../../helpers/api';
import { spotlightTeamMedia } from './spotlight-team-media';
import { carImageUrl, teamLogoUrl } from '../../helpers/f1Assets';
import { optionalNumber } from '../../helpers/presentation';
import Hero from './Hero';
import { HomeIcon } from './HomeIcon';
import { spotlightSlots, type SpotlightSlot } from './spotlight-model';
import { useSpotlightData } from './useSpotlightData';
import { useMediaQuery } from '../../helpers/useMediaQuery';
import './home-spotlight.css';
import { useCircularSpotlight } from './useCircularSpotlight';
import { homeTeamIdentity } from './team-identity';
import { DriverPortrait } from '../../components/DriverPortrait';
import { TeamLogo } from '../../components/TeamLogo';

const memberKeys = ['race', 'driver-1', 'driver-2', 'team'];
function MediaImage({ sources, className }: { sources: string[]; className: string }) {
  const [index, setIndex] = useState(0);
  if (index >= sources.length) return null;
  return <img className={className} src={sources[index]} alt="" width="640" height="400" loading="lazy" decoding="async" onError={() => setIndex(value => value + 1)} />;
}
function FavoriteSlide({ slot, season, loaded, failed, favoritesPath, onRetry, favoritesFailed }: { slot: SpotlightSlot; season: number; loaded: boolean; failed: boolean; favoritesPath: string; onRetry: () => void; favoritesFailed: boolean }) {
  const { t: translatePage } = usePageLanguage();
  const { entry, kind, favorite, unavailable } = slot;
  const team = kind === 'team';
  if (!entry) return <section className="home-favorite-card home-favorite-empty" aria-label={team ? translatePage("Команда") : translatePage("Пилот")}>
    <HomeIcon name={team ? 'teams' : 'drivers'} />
    <h2>{!loaded ? translatePage("Загружаем…") : failed ? translatePage("Данные недоступны") : unavailable ? translatePage("Нет данных за этот сезон") : team ? translatePage("Ваша команда") : translatePage("Ваш пилот")}</h2>
    <p>{unavailable ? translatePage("Сохранённый выбор остаётся в избранном.") : translatePage("Выберите, за кем следить в чемпионате.")}</p>
    {failed ? <button type="button" className="home-glass-button" onClick={onRetry}>{translatePage("Обновить данные")}</button> : <Link className="home-glass-button" to={favoritesPath}>{translatePage(team ? "Выбрать команду" : "Выбрать пилота")}<HomeIcon name="chevronRight" /></Link>}
  </section>;
  const points = optionalNumber(entry.points), position = optionalNumber(entry.position);
  const details = team ? `/constructor-details?constructorId=${encodeURIComponent(entry.constructorId || entry.name)}&season=${season}`
    : `/driver-details?code=${encodeURIComponent(entry.code || '')}&driverId=${encodeURIComponent(entry.driverId || '')}&season=${season}`;
  const teamName = team ? entry.name : entry.constructorName || '';
  const official = spotlightTeamMedia(entry.constructorId || '', teamName, season);
  const media = { logo: [...official.logo, teamLogoUrl(entry.constructorId || '', teamName, season)], car: [...official.car, carImageUrl(teamName, season)] };
  const src = entry.imageUrl || apiAssetUrl('/api/pilot-portrait', { code: entry.code, name: entry.name, season, strict: true });
  return <section className={`home-favorite-card${team ? ' home-favorite-card--team' : ''}`} aria-label={entry.name} data-team={homeTeamIdentity(entry.constructorId || '', teamName)}>
    {team && <span className="home-team-logo" aria-hidden="true"><TeamLogo name={entry.name} id={entry.constructorId} season={season} size={72} /></span>}
    <div className={team ? 'home-team-car' : 'home-favorite-watermark'} aria-hidden="true"><MediaImage key={media.logo[0]} sources={team ? media.car : media.logo} className="home-team-backdrop-image" /></div>
    <div className="home-favorite-copy">
      <div className="home-favorite-kind"><HomeIcon name={favorite ? 'favorite' : team ? 'teams' : 'drivers'} /><span>{favorite ? team ? translatePage("Избранная команда") : translatePage("Избранный пилот") : !position ? translatePage("Состав сезона") : team ? translatePage("Лидер среди команд") : translatePage("В лидерах сезона")}</span></div>
      <div className="home-favorite-identity"><h2>{entry.name}</h2></div>
      <p className="home-favorite-team">{team ? translatePage("Кубок конструкторов") : entry.constructorName || translatePage("Сезон {{0}}", [(season)])}</p>
      {position != null && position > 0 && <dl className="home-favorite-stats"><div><dt>{translatePage("Очки")}</dt><dd>{points?.toLocaleString('ru-RU') ?? '—'}</dd></div><div><dt>{translatePage("Место")}</dt><dd>{position}</dd></div></dl>}
      {favoritesFailed && <div className="home-favorite-error" role="status">{translatePage(position ? "Избранное не загрузилось. Показаны лидеры. " : "Избранное не загрузилось.")}<button type="button" className="home-glass-button" onClick={onRetry}>{translatePage("Повторить")}</button></div>}
    </div>
    {!team && <div className="home-spotlight-art" aria-hidden="true"><DriverPortrait code={entry.code} name={entry.name} season={season} src={src} /></div>}
    <Link className="home-favorite-name home-favorite-open" to={details} aria-label={`${team ? 'О команде' : 'О пилоте'}: ${entry.name}`} />
  </section>;
}
function PersonalizeSlide() {
  const { t } = useLanguage();
  return <section className="home-favorite-card home-personalize" aria-labelledby="home-personalize-title">
    <div className="home-favorite-copy">
      <h2 id="home-personalize-title">{t('Ваша команда.')}<br />{t('Ваши пилоты.')}</h2>
      <p>{t('Зарегистрируйтесь, чтобы видеть здесь своих фаворитов и их очки.')}</p>
      <Link className="home-glass-button home-glass-button--primary" to="/account?mode=register">{t('Создать аккаунт')}<HomeIcon name="chevronRight" /></Link>
    </div>
    <div className="home-personalize-symbols" aria-hidden="true"><span><HomeIcon name="drivers" /></span><span><HomeIcon name="drivers" /></span><span><HomeIcon name="teams" /></span></div>
  </section>;
}
export function HomeSpotlight({ recent, season }: { recent: LatestResult | null; season: number }) {
  const { t: translatePage } = usePageLanguage();
  const hero = useHeroData(), auth = useAuthState();
  const wide = useMediaQuery('(min-width: 1200px)');
  const { data, retry } = useSpotlightData(season, auth);
  const [params, setParams] = useSearchParams();
  const keys = auth.signedIn ? memberKeys : memberKeys.slice(0, 2);
  const count = keys.length;
  const requested = params.get('spotlight') || 'race';
  const active = Math.max(0, keys.indexOf(requested));
  const slots = spotlightSlots(data?.drivers || [], data?.teams || [], data?.favorites || { drivers: [], teams: [] });
  const guest = !auth.signedIn;
  const visibleSlots = guest ? slots.slice(0, 1) : slots;
  const labels = ['Ближайшая гонка', ...visibleSlots.map((slot, i) => guest ? 'Персонализировать главную' : slot.entry?.name || (i === 2 ? 'Команда' : `Пилот ${i + 1}`))];
  useEffect(() => {
    if (auth.loaded && !auth.signedIn && requested !== 'race' && requested !== 'driver-1') {
      setParams(previous => { const next = new URLSearchParams(previous); next.set('spotlight', 'driver-1'); return next; }, { replace: true, preventScrollReset: true });
    }
  }, [auth.loaded, auth.signedIn, requested, setParams]);
  const { viewport, select } = useCircularSpotlight(count, active, wide, index => {
    setParams(previous => { const next = new URLSearchParams(previous); if (index) next.set('spotlight', keys[index]); else next.delete('spotlight'); return next; }, { replace: true, preventScrollReset: true });
  });
  useLayoutEffect(() => {
    if (!wide || !auth.signedIn) return;
    const team = viewport.current?.querySelector<HTMLElement>('[data-slide-index="3"]');
    const screen = viewport.current?.closest<HTMLElement>('.home-screen');
    if (!team || !screen) return;
    // Anchor the personal column below the actual team height, independent of details.
    const measure = () => screen.style.setProperty('--home-team-height', `${team.getBoundingClientRect().height}px`);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(team);
    return () => { observer.disconnect(); screen.style.removeProperty('--home-team-height'); };
  }, [wide, auth.signedIn, viewport]);
  return <section className="home-spotlight" aria-label={translatePage("Гонка, пилоты и команда")} aria-roledescription={wide ? undefined : 'карусель'}>
    <div className="home-spotlight-viewport" ref={viewport} tabIndex={wide ? undefined : 0} aria-label={translatePage("Слайды гонки, пилотов и команды")} onKeyDown={event => {
      if ((event.target as Element).closest('dialog')) return;
      if (event.key === 'ArrowRight' || event.key === 'ArrowLeft') { event.preventDefault(); select(active + (event.key === 'ArrowRight' ? 1 : -1)); }
    }}>
      <div className="home-spotlight-buffer" aria-hidden="true" inert />
      <div className="home-spotlight-slide" data-slide-index="0" role="group" aria-roledescription={wide ? undefined : 'слайд'} aria-label={wide ? translatePage("Ближайшая гонка") : translatePage("1 из {{0}} — ближайшая гонка", [(count)])} inert={!wide && active !== 0}>
        <Hero nextRace={hero.nextRace} schedule={hero.schedule} userTz={hero.userTz} loaded={hero.loaded} onRetry={() => void hero.load()} />
      </div>
      {visibleSlots.map((slot, index) => <div key={keys[index + 1]} className="home-spotlight-slide" data-slide-index={index + 1} role="group" aria-roledescription={wide ? undefined : 'слайд'} aria-label={wide ? labels[index + 1] : translatePage("{{0}} из {{1}} — {{2}}", [index + 2, count, translatePage(labels[index + 1])])} inert={!wide && active !== index + 1}>
        {guest && auth.loaded ? <>
          {wide && recent?.session && recent.round && <Link className="home-recent" to={resultLink(recent, season)}>
            <span>{recent.race_name} · {recent.season}</span>
            <strong>{translatePage(({ race: 'Гонка', sprint: 'Спринт', quali: 'Квалификация', 'sprint-quali': 'Квалификация спринта', practice: 'Практика' })[recent.session])} {recent.practice || ''} ↗</strong>
            <b>{recent.top?.map((code, place) => `${place + 1}\u00a0${code}`).join(' · ')}</b>
          </Link>}
          <PersonalizeSlide />
        </> : <FavoriteSlide slot={slot} season={season} loaded={Boolean(data)} failed={Boolean(data?.failed)} favoritesPath={auth.signedIn ? `/favorites?tab=${slot.kind === 'team' ? 'teams' : 'drivers'}` : '/account'} onRetry={retry} favoritesFailed={Boolean(data?.favoritesFailed)} /> }
      </div>)}
      <div className="home-spotlight-buffer" aria-hidden="true" inert />
    </div>
    <div className="home-spotlight-controls">
      <div className="home-spotlight-pages" aria-label={translatePage("Выбрать слайд")}>{keys.map((key, index) => <button type="button" key={key} onClick={() => select(index)} aria-label={translatePage("{{0}} из {{1}}: {{2}}", [index + 1, count, translatePage(labels[index])])} aria-current={active === index ? 'true' : undefined}><span /></button>)}</div>
    </div>
    <p className="home-sr-only" hidden={wide} aria-live="polite" aria-atomic="true">{active + 1}{translatePage(" из ")}{count}: {translatePage(labels[active])}</p>

  </section>;
}
