import { lazy, Suspense } from 'react';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useLanguage } from '../../helpers/language';
import { Link } from 'react-router-dom';
import { AnimatedTrackMap } from '../../components/AnimatedTrackMap';
import { useVisibleClock } from '../../helpers/useVisibleClock';
import { formatTimezoneLabel } from '../../helpers/timezone';
import type { NextRaceResponse, SessionItem } from '../../context/HeroDataContext';
import { countdownLabel, raceStart } from './home-session';
import { HomeIcon } from './HomeIcon';
import { RaceFlagBackdrop } from '../../components/RaceFlagBackdrop';

const HomeCircuit = lazy(() => import('../../components/DetailedTrackMap').then(m => ({ default: m.DetailedTrackMap })));

export default function Hero({ nextRace: race, schedule, userTz, loaded, onRetry }: {
  nextRace: NextRaceResponse | null; schedule: SessionItem[]; userTz: string; loaded: boolean; onRetry: () => void;
}) {
  const { t: translatePage } = usePageLanguage();
  const { t, language } = useLanguage();
  const now = useVisibleClock(30000, race?.status === 'ok');
  if (!race && !loaded) {
    return <section className="home-race home-race-state" aria-busy="true" aria-label={t('Ближайшая гонка')}>
      <p className="home-eyebrow">{t('Ближайшая гонка')}</p><h2 role="status">{t('Загружаем уик-энд…')}</h2>
      <p>{t('Дата старта и расписание появятся здесь.')}</p>
    </section>;
  }
  if (race?.status === 'error' || !race) {
    return <section className="home-race home-race-state">
      <p className="home-eyebrow">{t('Ближайшая гонка')}</p><h2>{t('Не удалось загрузить этап')}</h2>
      <p>{t('Проверьте подключение и повторите загрузку.')}</p>
      <button className="home-race-cta" type="button" onClick={onRetry}>{t('Повторить загрузку')}</button>
    </section>;
  }
  const finished = race.status === 'season_finished';
  const cancelled = Boolean(race.is_cancelled);
  const inactive = finished || cancelled;
  const title = finished ? t('Сезон завершён') : race.event_name || t('Название этапа уточняется');
  const start = raceStart(schedule, race);
  const date = start ? new Date(start) : null;
  const upcoming = !inactive && Boolean(start && Date.parse(start) > now);
  const countdown = cancelled ? t('Этап отменён. Выберите другую гонку в календаре.')
    : finished ? t('Итоги чемпионата — в зачёте ниже.')
    : start ? Date.parse(start) > now ? countdownLabel(start, now, language) : t('Плановое время старта прошло')
    : t('Время старта уточняется');

  const outline = race.event_name && <AnimatedTrackMap fitRoute eventName={race.event_name} location={race.location} season={race.season} className="home-circuit-map" svgClassName="home-circuit-svg" loadingClassName="home-circuit-loading" />;
  return <section className={`home-race race-flag-scene${inactive ? ' home-race--inactive' : ''}`} aria-labelledby="home-race-title">
    {!finished && <RaceFlagBackdrop country={race.country} eventName={race.event_name} />}
    <div className="home-race-copy">
      {!inactive && <p className="home-eyebrow">{t('Ближайший Гран-при')} · {race.season}</p>}
      <h2 id="home-race-title">{translatePage(title)}</h2>
      {!finished && <p className="home-race-location"><span>{[race.location, race.country].filter(Boolean).join(' · ') || t('Место уточняется')}</span>{race.round && <span>{t('Этап')} {race.round}</span>}</p>}
    </div>
    {!inactive && <div className="home-race-details">
      <div className="home-race-ticket">
        <span className="home-ticket-label">{t('Старт гонки')}</span>
        {date && start ? <time className="home-race-date" dateTime={start}>
          <span>{date.toLocaleDateString(language === 'en' ? 'en-GB' : 'ru-RU', { timeZone: userTz, day: 'numeric', month: 'long', weekday: 'short' })}</span>
          <strong>{date.toLocaleTimeString(language === 'en' ? 'en-GB' : 'ru-RU', { timeZone: userTz, hour: '2-digit', minute: '2-digit' })}</strong>
          <small className="home-ticket-timezone">{formatTimezoneLabel(userTz, language)}</small>
        </time> : <><p className="home-race-unconfirmed">{t('Расписание уточняется')}</p><span className="home-ticket-timezone">{formatTimezoneLabel(userTz, language)}</span></>}
      </div>
      {race.event_name && <div className="home-circuit">
        {race.season ? <Suspense fallback={null}>
          <HomeCircuit key={race.event_name + race.season} eventName={race.event_name} location={race.location} season={race.season} preview={outline} prefer3D triggerLabel={t('Подробная схема')+' ↗'} />
        </Suspense> : outline}
      </div>}
    </div>}
    <div className="home-race-actions">
      <p className={`home-race-countdown${upcoming ? ' home-race-countdown--upcoming' : ''}`}>{upcoming && <HomeIcon name="clock" />}<span>{countdown}</span></p>
      {inactive && <Link to="/season" className="home-race-cta" data-analytics-action="calendar_open">{t('Открыть календарь')} <span aria-hidden="true">↗</span></Link>}
    </div>
  </section>;
}
