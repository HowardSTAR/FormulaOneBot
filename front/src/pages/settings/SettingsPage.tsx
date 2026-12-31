import SignInMethods from '../account/SignInMethods';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useState, useEffect, useMemo } from "react";
import { LanguageSwitch } from '../../components/LanguageSwitch';
import { useLanguage } from '../../helpers/language';
import { BackButton } from "../../components/BackButton";
import { deviceStatus } from '../../helpers/devicePush';
import { apiRequest } from "../../helpers/api";
import { CustomSelect } from "../../components/CustomSelect";
import { hapticSelection, hapticImpact } from "../../helpers/telegram";
import { visibleInterval } from "../../helpers/visibleInterval";
import { HomeIcon, type HomeIconName } from '../index/HomeIcon';
import { useAuthState } from '../../helpers/auth';
import { SettingsDayClock } from './SettingsDayClock';
import FanSettings from '../../components/FanSettings';
import './settings.css';
import { Link, useBlocker } from 'react-router-dom';
import { useHeroData } from '../../context/useHeroData';
import { FIXED_TIMEZONE_OPTIONS, timezoneName } from '../../helpers/presentation';
import { notificationChannels, notificationTopics, type Channel } from '../../helpers/onboarding';
import { NOTIFY_OPTIONS, selectedIntervals, toggleInterval } from '../../helpers/reminderIntervals';

type SettingsResponse = { timezone?: string; notify_before?: number; notify_before_minutes?: number[]; notifications_enabled?: boolean; reminder_sessions?: number; results_spoiler?: boolean; race_recap_enabled?: boolean; notification_topics?: number; notification_channel?: Channel | null; telegram_linked?: boolean };
type ReminderSchedule = {
  push_enabled: boolean;
  sessions: { event: string | null; kind: string; label: string; english: string; start: string }[];
};
const SESSION_BITS: Record<string, number> = { practice1: 1, practice2: 1, practice3: 1, quali: 2, race: 4, sprint_quali: 8, sprint: 16 };
const SESSION_OPTIONS = [
  { bit: 1, icon: 'drivers', label: "Практики", detail: "FP1, FP2 и FP3" },
  { bit: 2, icon: 'quali', label: "Квалификация", detail: "Борьба за стартовую решётку" },
  { bit: 8, icon: 'sprintQuali', label: "Спринт-квалификация", detail: "Стартовая решётка спринта" },
  { bit: 16, icon: 'sprint', label: "Спринт", detail: "Короткая гонка" },
  { bit: 4, icon: 'race', label: "Гонка", detail: "Главная гонка уик-энда" },
] satisfies { bit: number; icon: HomeIconName; label: string; detail: string }[];

function SettingsPage({ embedded = false }: { embedded?: boolean }) {
  const { t: translatePage } = usePageLanguage();
  const auth = useAuthState();
  const { t, language } = useLanguage();
  const { setUserTimezone } = useHeroData();
  const [timezone, setTimezone] = useState("Etc/GMT-3");
  const [notifyBefore, setNotifyBefore] = useState(60);
  const [notifyBeforeMinutes, setNotifyBeforeMinutes] = useState<number[]>([60]);
  const [notificationsEnabled, setNotificationsEnabled] = useState(false);
  const [reminderSessions, setReminderSessions] = useState(31);
  const [notificationTopicMask, setNotificationTopicMask] = useState(31);
  const [notificationChannel, setNotificationChannel] = useState<Channel | null>(null);
  const [deviceSubscribed, setDeviceSubscribed] = useState(false);
  useEffect(() => {
    let active = true;
    const check = () => { void deviceStatus().then(status => {
      if (active) setDeviceSubscribed(!!status && !status.needs_refresh && !status.delivery_error
        && 'Notification' in window && Notification.permission === 'granted');
    }).catch(() => { if (active) setDeviceSubscribed(false); }); };
    check();
    window.addEventListener('focus', check);
    return () => { active = false; window.removeEventListener('focus', check); };
  }, []);
  const [telegramLinked, setTelegramLinked] = useState(false);
  const [raceRecapEnabled, setRaceRecapEnabled] = useState(false);
  const [resultsSpoiler, setResultsSpoiler] = useState(false);
  const [reminderSchedule, setReminderSchedule] = useState<ReminderSchedule | 'unavailable' | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [clockTick, setClockTick] = useState(() => Date.now());
  const [toast, setToast] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState('');
  const [attempt, setAttempt] = useState(0);
  const draft = JSON.stringify({timezone, notify_before: notifyBeforeMinutes[0] ?? notifyBefore, notify_before_minutes: notifyBeforeMinutes, notifications_enabled: notificationsEnabled, reminder_sessions: reminderSessions, results_spoiler: resultsSpoiler, race_recap_enabled: raceRecapEnabled, notification_topics: notificationTopicMask, notification_channel: notificationChannel});
  const dirty = loaded && draft !== saved;
  const blocker = useBlocker(({currentLocation, nextLocation}) => dirty && currentLocation.pathname !== nextLocation.pathname);
  useEffect(() => {
    if (blocker.state !== 'blocked') return;
    if (window.confirm(t('Настройки не сохранены. Уйти и потерять изменения?'))) blocker.proceed();
    else blocker.reset();
  }, [blocker, t]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (dirty) { event.preventDefault(); event.returnValue = ''; } };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  const timePreview = useMemo(() => {
    try {
      const timeString = new Date(clockTick).toLocaleTimeString(language === 'en' ? 'en-GB' : 'ru-RU', {
        timeZone: timezone,
        hour: "2-digit",
        minute: "2-digit",
      });
      return timeString;
    } catch {
      return "--:--";
    }
  }, [timezone, clockTick, language]);

  useEffect(() => {
    return visibleInterval(() => setClockTick(Date.now()), 30_000);
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(false), 3000);
    return () => window.clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    let cancelled = false;
    setLoaded(false); setError('');
    apiRequest<SettingsResponse>("/api/account/settings")
      .then((s) => {
        if (cancelled) return;
        if (s?.timezone) setTimezone(s.timezone);
        if (s?.notify_before != null) setNotifyBefore(s.notify_before);
        const intervals = selectedIntervals(s.notify_before_minutes, s.notify_before ?? 60);
        setNotifyBeforeMinutes(intervals);
        if (s?.notifications_enabled !== undefined) setNotificationsEnabled(Boolean(s.notifications_enabled));
        setReminderSessions(s.reminder_sessions ?? 31);
        setResultsSpoiler(Boolean(s.results_spoiler));
        setRaceRecapEnabled(Boolean(s.race_recap_enabled));
        setNotificationTopicMask(s.notification_topics ?? 31);
        setNotificationChannel(s.notification_channel ?? null);
        setTelegramLinked(Boolean(s.telegram_linked));
        setSaved(JSON.stringify({timezone: s.timezone || 'Etc/GMT-3', notify_before: intervals[0] ?? s.notify_before ?? 60, notify_before_minutes: intervals, notifications_enabled: Boolean(s.notifications_enabled), reminder_sessions: s.reminder_sessions ?? 31, results_spoiler: Boolean(s.results_spoiler), race_recap_enabled: Boolean(s.race_recap_enabled), notification_topics: s.notification_topics ?? 31, notification_channel: s.notification_channel ?? null}));
        setLoaded(true);
      })
      .catch(() => { if (!cancelled) setError("Не удалось загрузить настройки. Попробуйте повторить запрос."); });
    return () => {
      cancelled = true;
    };
  }, [attempt]);

  useEffect(() => {
    if (!auth.signedIn || !loaded) return;
    let active = true;
    void apiRequest<ReminderSchedule>('/api/account/reminder-schedule').then(result => {
      if (active) setReminderSchedule(result);
    }).catch(() => { if (active) setReminderSchedule('unavailable'); });
    return () => { active = false; };
  }, [auth.signedIn, loaded, attempt]);

  const upcoming = useMemo(() => {
    if (!reminderSchedule || reminderSchedule === 'unavailable') return null;
    let next: { session: ReminderSchedule['sessions'][number]; due: Date; start: Date } | null = null;
    for (const session of reminderSchedule.sessions ?? []) {
      if (!(reminderSessions & SESSION_BITS[session.kind])) continue;
      const start = new Date(session.start);
      for (const minutes of notifyBeforeMinutes) {
        const due = new Date(+start - minutes * 60_000);
        if (+due >= clockTick && (!next || due < next.due)) next = { session, due, start };
      }
    }
    return next;
  }, [reminderSchedule, reminderSessions, notifyBeforeMinutes, clockTick]);
  let reminderZone = timezone;
  try { new Intl.DateTimeFormat('en-GB', { timeZone: timezone }); }
  catch { reminderZone = 'Europe/Moscow'; }
  const reminderTime = (date: Date) => new Intl.DateTimeFormat(language === 'en' ? 'en-GB' : 'ru-RU', {
    timeZone: reminderZone, weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  }).format(date);
  const telegramDelivery = telegramLinked && (notificationChannel === 'telegram' || notificationChannel === null);
  const pushDelivery = deviceSubscribed && reminderSchedule !== 'unavailable' && reminderSchedule?.push_enabled
    && (notificationChannel === 'web' || notificationChannel === null);
  const delivery = [
    ...(telegramDelivery ? ['Telegram'] : []), ...(pushDelivery ? [t('Push на устройстве')] : []),
  ].join(' · ') || t('Только история на сайте');
  const dueHour = upcoming ? Number(new Intl.DateTimeFormat('en-GB', { timeZone: reminderZone, hour: 'numeric', hourCycle: 'h23' }).format(upcoming.due)) : null;
  const reminderSound = telegramDelivery && dueHour !== null
    ? t(notificationsEnabled && dueHour >= 10 && dueHour < 21 ? 'Со звуком' : 'Без звука') : '';

  const saveSettings = async () => {
    if (saving || !loaded || !dirty) return;
    setSaving(true);
    setError("");
    setToast(false);
    try {
      await apiRequest(
        "/api/account/settings",
        JSON.parse(draft),
        "POST"
      );
      setToast(true);
      setUserTimezone(timezone);
      setSaved(draft);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось сохранить настройки");
    } finally {
      setSaving(false);
    }
  };

  const timezoneOptions = useMemo(() => {
    const fixed = FIXED_TIMEZONE_OPTIONS.map(option => ({ value: option.value, label: timezoneName(option.value, undefined, t) }));
    return fixed.some(item => item.value === timezone)
      ? fixed : [...fixed, { value: timezone, label: timezoneName(timezone, undefined, t) }];
  }, [timezone, t]);
  const timezoneLabel = timezoneOptions.find((item) => item.value === timezone)?.label || timezone;
  const notifyLabel = notifyBeforeMinutes.map(minutes => language === 'en' ? `${minutes} min` : NOTIFY_OPTIONS.find(item => item.value === minutes)?.label || `${minutes} минут`).join(', ');
  let localMinutes: number | null = null;
  try {
    const parts = new Intl.DateTimeFormat('en', { timeZone: timezone, hour: 'numeric', minute: 'numeric', hourCycle: 'h23' }).formatToParts(new Date(clockTick));
    localMinutes = Number(parts.find(part => part.type === 'hour')?.value) * 60 + Number(parts.find(part => part.type === 'minute')?.value);
  } catch { /* Unknown timezone must not crash settings. */ }
  const quietNow = !notificationsEnabled || localMinutes === null || localMinutes >= 21 * 60 || localMinutes < 10 * 60;

  return (
    <div className="settings-page">
      {!embedded && <BackButton />}
      <header className="settings-header">
        <div>
          <h1>{t('Настройки')}</h1>
          <p>{t('Главная, время и напоминания о гоночном уик-энде.')}</p>
        </div>
      </header>
      <section className="settings-panel settings-language" aria-labelledby="settings-language-heading">
        <h2 id="settings-language-heading">{t('Язык')}</h2>
        <LanguageSwitch />
      </section>

      {auth.signedIn && <SignInMethods source="settings" dirty={dirty} />}
      {auth.signedIn&&<FanSettings/>}
      <section className="settings-panel settings-home" aria-labelledby="settings-home-heading">
        <h2 id="settings-home-heading">{t('Кто на главной')}</h2>
        <p>{t('Выберите двух пилотов и одну команду из избранного. Их очки и места появятся на главной — на компьютере и на телефоне.')}</p>
        <Link className="settings-push-link" to="/favorites"><HomeIcon name="favorite" /><span><strong>{t('Выбрать пилотов и команду')}</strong><small>{t('Из избранного для главной')}</small></span><HomeIcon name="chevronRight" /></Link>
      </section>
      {!loaded && error ? <section className="settings-load-error" role="alert">
        <h2>{t('Настройки не загрузились')}</h2>
        <p>{t(error)}</p>
        <button type="button" className="settings-retry" onClick={() => setAttempt(value => value + 1)}>{t('Повторить загрузку')}</button>
      </section> : <form className="settings-layout" onSubmit={event => { event.preventDefault(); hapticImpact('medium'); void saveSettings(); }}>
        <div className="settings-fields" aria-busy={!loaded}>
          {!loaded && <p className="settings-loading" role="status">{t('Загружаем ваши настройки…')}</p>}
          <section className="settings-panel" aria-labelledby="settings-time-heading">
            <h2 id="settings-time-heading">{t('Время и напоминания')}</h2>
            <div className="settings-timezone">
              <label htmlFor="settings-timezone">{t('Часовой пояс')}</label>
              <span className="settings-time-preview"><HomeIcon name="clock" />{loaded ? `${t('Сейчас')}: ${timePreview}` : t('Загружаем время…')}</span>
              <CustomSelect id="settings-timezone" ariaLabel={t('Часовой пояс')} options={timezoneOptions} value={timezone} onChange={(v) => setTimezone(String(v))} disabled={!loaded || saving} />
              <p>{t('Задаёт тихие часы и время сообщений в старых клиентах Telegram. Расписание на сайте и в Mini App использует время устройства.')}</p>
            </div>
            <fieldset className="settings-intervals" disabled={!loaded || saving} aria-describedby="settings-intervals-hint">
              <legend>{t('Уведомлять заранее')}</legend>
              <p id="settings-intervals-hint">{t('Выберите один или несколько интервалов.')}</p>
              <div className="settings-interval-grid">
                {NOTIFY_OPTIONS.map(({value, label}) => (
                  <label key={value} className="settings-interval">
                    <input name="notify_before_minutes" value={value} type="checkbox" checked={notifyBeforeMinutes.includes(value)} onChange={() => { hapticSelection(); setNotifyBeforeMinutes(current => toggleInterval(current, value)); }} />
                    <span>{language === 'en' ? `${value} min` : translatePage(label)}</span>
                  </label>
                ))}
              </div>
              {loaded && notifyBeforeMinutes.length === 0 && <p role="status">{t('Напоминания о старте выключены. Результаты и другие сообщения остаются без изменений.')}</p>}
            </fieldset>
            <fieldset className="settings-sessions" disabled={!loaded || saving} aria-describedby="settings-sessions-hint">
              <legend>{t('Напоминания о старте')}</legend>
              <p id="settings-sessions-hint">{t('Выберите сессии, за которыми следите.')}</p>
              <div className="settings-session-grid">
              {SESSION_OPTIONS.map(({ bit, icon, label, detail }) => (
                <label key={bit} className={`settings-session${bit === 4 ? ' settings-session-race' : ''}`}>
                  <HomeIcon name={icon} />
                  <span><strong>{t(label)}</strong><small>{t(detail)}</small></span>
                  <input name="reminder_sessions" value={bit} type="checkbox" checked={Boolean(reminderSessions & bit)} onChange={() => { hapticSelection(); setReminderSessions((current) => current ^ bit); }} />
                </label>
              ))}
              </div>
              {loaded && reminderSessions === 0 && <p role="status">{t('Напоминания о начале сессий отключены. Остальные уведомления остаются без изменений.')}</p>}
            </fieldset>
          </section>

          <section className="settings-panel" aria-labelledby="settings-topics-heading">
            <h2 id="settings-topics-heading">{t('Категории и доставка')}</h2>
            <fieldset className="settings-sessions" disabled={!loaded || saving}>
              <legend>{t('Что ещё получать')}</legend>
              <div className="settings-session-grid">
                {notificationTopics.map(({ bit, label }) => <label key={bit} className="settings-session">
                  <span><strong>{t(label)}</strong></span>
                  <input name="notification_topics" type="checkbox" value={bit} checked={Boolean(notificationTopicMask & bit)} onChange={() => setNotificationTopicMask(value => value ^ bit)} />
                </label>)}
              </div>
              <label className="settings-toggle-row">
                <span><strong>{t('Разбор в карточке итогов')}</strong><small>{t('Telegram добавит главные моменты в сообщение с итогами гонки.')}</small></span>
                <input name="race_recap_enabled" className="settings-switch" type="checkbox" role="switch" disabled={!(notificationTopicMask & 1)}
                  checked={raceRecapEnabled} onChange={event => setRaceRecapEnabled(event.target.checked)} />
              </label>
            </fieldset>
            <div className="settings-timezone">
              <label htmlFor="settings-notification-channel">{t('Куда отправлять')}</label>
              <CustomSelect id="settings-notification-channel" ariaLabel={t('Куда отправлять')}
                options={[
                  ...(notificationChannel === null ? [{ value: 'legacy', label: t('Подключённые каналы') }] : []),
                  ...notificationChannels.filter(item => item.value !== 'telegram' || telegramLinked).map(item => ({ value: item.value, label: t(item.label) })),
                ]}
                value={notificationChannel ?? 'legacy'} disabled={!loaded || saving}
                onChange={value => setNotificationChannel(value as Channel)} />
              {notificationChannel === 'web' && <Link to="/notifications">{t('Включить push на устройстве')}</Link>}
              {!telegramLinked && <Link to="/account">{t('Привязать Telegram')}</Link>}
            </div>
          </section>

          <section className="settings-panel" aria-labelledby="settings-messages-heading">
            <h2 id="settings-messages-heading">{t('Сообщения в Telegram')}</h2>
            <label className="settings-toggle-row">
              <span><strong id="settings-sound-label">{t('Звук сообщений')}</strong><small id="settings-sound-hint">{t('Сообщения приходят в обоих режимах. С 21:00 до 10:00 по выбранному поясу звук всегда выключен.')}</small></span>
              <input name="notifications_enabled" aria-labelledby="settings-sound-label" aria-describedby="settings-sound-hint" className="settings-switch" type="checkbox" role="switch" disabled={!loaded || saving} checked={notificationsEnabled} onChange={(e) => { hapticSelection(); setNotificationsEnabled(e.target.checked); }} />
            </label>
            <label className="settings-toggle-row">
              <span><strong id="settings-spoiler-label">{t('Фото результатов под спойлером')}</strong><small id="settings-spoiler-hint">{t('Классификация будет скрыта, пока вы не откроете картинку в Telegram.')}</small></span>
              <input name="results_spoiler" aria-labelledby="settings-spoiler-label" aria-describedby="settings-spoiler-hint" className="settings-switch" type="checkbox" role="switch" disabled={!loaded || saving} checked={resultsSpoiler} onChange={(e) => { hapticSelection(); setResultsSpoiler(e.target.checked); }} />
            </label>
          </section>
          <div className="settings-save">
            <div className="settings-save-feedback">
              {error ? <p className="settings-error" role="alert">{t(error)}</p> : <p role="status">{saving ? t('Сохраняем настройки…') : !loaded ? t('Загрузка настроек…') : dirty ? t('Есть несохранённые изменения') : toast ? t('Настройки сохранены') : t('Все изменения сохранены')}</p>}
            </div>
            <button type="submit" className="settings-save-button" data-analytics-action="settings_save" disabled={saving || !loaded || !dirty}>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m5 12 4 4L19 6" /></svg>
              {saving ? t('Сохранение…') : t('Сохранить настройки')}
            </button>
          </div>
        </div>

        <aside className="settings-summary" aria-labelledby="settings-summary-heading">
          <h2 id="settings-summary-heading">{t('Ваш гоночный день')}</h2>
          <p className="settings-summary-state"><span aria-hidden="true" />{!loaded ? t('Загружаем настройки…') : dirty ? t('Предпросмотр изменений') : t('Сохранённые настройки')}</p>
          <div className="settings-next-reminder">
            <h3>{t('Ближайшее напоминание')}</h3>
            {!loaded || !reminderSchedule ? <p>{t('Загружаем расписание…')}</p>
              : !notifyBeforeMinutes.length || !reminderSessions ? <p>{t('Напоминания о старте выключены.')}</p>
              : reminderSchedule === 'unavailable' ? <p>{t('Расписание напоминаний временно недоступно.')}</p>
              : upcoming ? <>
                <strong>{language === 'en' ? upcoming.session.english : upcoming.session.label}{upcoming.session.event && ` · ${upcoming.session.event}`}</strong>
                <p>{t('Старт {{0}}', [reminderTime(upcoming.start)])}</p>
                <p>{t('Напомним {{0}}', [reminderTime(upcoming.due)])} · {delivery}{reminderSound && ` · ${reminderSound}`}</p>
                {notificationChannel === 'web' && !pushDelivery && <p>{t('Push ещё нужно включить на устройстве.')}</p>}
              </> : <p>{t('Ближайших напоминаний в расписании пока нет.')}</p>}
          </div>
          <SettingsDayClock time={timePreview} minutes={localMinutes} loaded={loaded} sound={notificationsEnabled} quiet={quietNow} draft={dirty} />
          <dl>
            <div><dt>{t('Часовой пояс')}</dt><dd>{loaded ? timezoneLabel : '—'}</dd></div>
            <div><dt>{t('Напоминания')}</dt><dd>{!loaded ? '—' : notifyBeforeMinutes.length && reminderSessions ? language === 'en' ? `${notifyLabel} before` : translatePage("За {{0}}", [(notifyLabel)]) : t('Отключены')}</dd></div>
            <div><dt>{t('Сессии')}</dt><dd>{loaded ? `${SESSION_OPTIONS.filter(({ bit }) => reminderSessions & bit).length} ${language === 'en' ? 'of' : 'из'} 5` : '—'}</dd></div>
            <div><dt>{t('Фото результатов')}</dt><dd>{!loaded ? '—' : resultsSpoiler ? t('Под спойлером') : t('Видны сразу')}</dd></div>
          </dl>
          <p className="settings-sync-note">{auth.personalized ? t('Настройки синхронизируются с вашим ботом Telegram.') : <>{t('Для сообщений в боте')} <Link to="/account">{t('подключите Telegram в аккаунте')}</Link>.</>}</p>
          <Link className="settings-push-link" to="/notifications"><HomeIcon name="notifications" /><span><strong>{t('Push на этом устройстве')}</strong><small>{t('Настраиваются отдельно')}</small></span><HomeIcon name="chevronRight" /></Link>
        </aside>
      </form>}
    </div>
  );
}

export default SettingsPage;
