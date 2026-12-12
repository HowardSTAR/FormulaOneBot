import { useLanguage } from '../../helpers/language';
import { trackHomeEvent } from '../../helpers/analytics';
import { Link } from 'react-router-dom';
import type { NextRaceResponse, SessionItem } from '../../context/HeroDataContext';
import { formatTimezoneLabel } from '../../helpers/timezone';
import { useVisibleClock } from '../../helpers/useVisibleClock';
import { orderedSessions, upcomingSession } from './home-session';
import { HomeIcon } from './HomeIcon';

export function WeekendBoard({ race, sessions, timezone, loaded, onRetry }: {
  race: NextRaceResponse | null; sessions: SessionItem[]; timezone: string; loaded: boolean; onRetry: () => void;
}) {
  const { t, language } = useLanguage();
  const now = useVisibleClock(30000);
  const inactive = race?.is_cancelled || race?.status === 'season_finished';
  const unavailable = inactive || race?.status === 'error';
  const timed = orderedSessions(sessions);
  const untimed = sessions.filter(session => !session.utc_iso || !Number.isFinite(Date.parse(session.utc_iso)));
  const rows = unavailable ? [] : [...timed, ...untimed];
  const next = upcomingSession(sessions, race, now);
  const details = race?.round ? `/next-race?season=${race.season}&round=${race.round}` : '/next-race';
  const status = !loaded ? t('Загружаем расписание…')
    : next?.utc_iso ? `${t(next.name)} · ${new Date(next.utc_iso).toLocaleString(language === 'en' ? 'en-GB' : 'ru-RU', { timeZone: timezone, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}`
    : rows.length ? t('Даты, время и все сессии этапа') : t('Расписание пока недоступно');

  if (inactive) return null;
  return <details className="home-schedule" onToggle={event => {
    if (event.currentTarget.open) trackHomeEvent('schedule_opened');
  }} key={`${race?.season}:${race?.round}:${race?.status}`}>
    <summary><HomeIcon name="calendar" /><span><strong>{t('Расписание')}</strong><small>{status}</small></span><HomeIcon name="chevronDown" /></summary>
    <div className="home-schedule-content">
      <p className="home-timezone">{formatTimezoneLabel(timezone, language)}</p>
      <ol className="home-sessions">{rows.map((session, index) => {
        const date = session.utc_iso && Number.isFinite(Date.parse(session.utc_iso)) ? new Date(session.utc_iso) : null;
        const isNext = session.utc_iso === next?.utc_iso && session.name === next?.name;
        return <li key={`${session.name}:${session.utc_iso}:${index}`}>
          <div className={isNext ? 'is-next' : undefined}>
            <span className="home-session-name">{t(session.name)}{isNext && <small>{t('Ближайшая сессия')}</small>}</span>
            {date ? <time dateTime={session.utc_iso}><span>{date.toLocaleDateString(language === 'en' ? 'en-GB' : 'ru-RU', { timeZone: timezone, day: 'numeric', month: 'short' })}</span><strong>{date.toLocaleTimeString(language === 'en' ? 'en-GB' : 'ru-RU', { timeZone: timezone, hour: '2-digit', minute: '2-digit' })}</strong></time> : <span className="home-session-unconfirmed">{t('Время уточняется')}</span>}
          </div>
        </li>;
      })}</ol>
      {rows.length > 0 && <Link to={details} data-analytics-action="session_open" className="home-text-action">{t('Об уик-энде')} ↗</Link>}
      {!rows.length && <div className="home-empty" role="status">
        <p>{!loaded ? t('Загружаем расписание…') : t('Подробное расписание пока недоступно. Попробуйте обновить данные.')}</p>
        {loaded && <button type="button" className="home-text-action" onClick={onRetry}>{t('Обновить расписание')}</button>}
      </div>}
    </div>
  </details>;
}
