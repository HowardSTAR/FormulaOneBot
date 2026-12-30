import { useLanguage as usePageLanguage } from '../../helpers/language';
import { CustomSelect } from '../../components/CustomSelect';
import { mergeInbox } from '../../helpers/inboxPages';
import { accountSubscription, disconnectDevice } from '../../helpers/devicePush';
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { apiRequest } from "../../helpers/api";
import { BackButton } from "../../components/BackButton";
import { HomeIcon } from "../index/HomeIcon";
import "./notifications.css";
import { notificationBody, NOTIFICATIONS_CHANGED_EVENT } from '../../helpers/notificationPresentation';
import { reminderBody, reminderClock, type ReminderTiming } from '../../helpers/reminderClock';
import { visibleInterval } from '../../helpers/visibleInterval';

type Item = { id: number; title: string; body: string; url: string; created_at: number; read_at: number | null; reminder?: ReminderTiming | null; prediction_url?: string; historical_snapshot?: boolean; priority?: "minimal" | "low" | "medium" | "critical" | "blocking" | null };
const priorityNames = { minimal: "Минимальный", low: "Низкий", medium: "Средний", critical: "Критический", blocking: "Блокирующий" };
type Inbox = { items: Item[]; unread: number; next_before: number | null; push: { enabled: boolean; public_key: string } };
function groupNotifications(items: Item[]) {
  const groups = new Map<string, Item & { copies: number }>();
  for (const item of items) {
    const key = JSON.stringify([item.url, item.title, item.reminder ? ['reminder', item.reminder.start_utc] : ['body', item.body]]);
    const previous = groups.get(key);
    if (previous) {
      previous.copies += 1;
      if (!item.read_at) previous.read_at = null;
    } else groups.set(key, { ...item, copies: 1 });
  }
  return [...groups.values()];
}
function keyBytes(key: string) {
  const value = atob(key.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4-key.length%4)%4));
  return Uint8Array.from(value, char => char.charCodeAt(0));
}
const supported = () => window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;

export default function NotificationsPage() {
  const { t: translatePage, locale: interfaceLocale } = usePageLanguage();
  const [data, setData] = useState<Inbox | null>(null);
  const [error, setError] = useState("");
  const [pushBusy, setPushBusy] = useState(false);
  const [moreBusy, setMoreBusy] = useState(false);
  const [readBusy, setReadBusy] = useState(false);
  const [pushError, setPushError] = useState("");
  const [readError, setReadError] = useState("");
  const [moreError, setMoreError] = useState("");
  const [category, setCategory] = useState('all');
  const [now, setNow] = useState(() => Date.now());
  const hasReminders = !!data?.items.some(item => item.reminder);
  useEffect(() => {
    if (!hasReminders) return;
    return visibleInterval(() => setNow(Date.now()), 1000);
  }, [hasReminders]);
  const requestSequence = useRef(0);
  const mutating = useRef(false);
  const [subscribed, setSubscribed] = useState(false);
  const [permission, setPermission] = useState<NotificationPermission | "unsupported">(
    supported() ? Notification.permission : "unsupported",
  );
  const standalone = window.matchMedia("(display-mode: standalone)").matches
    || !!(navigator as Navigator & { standalone?: boolean }).standalone;
  const ios = /iPhone|iPad|iPod/i.test(navigator.userAgent)
    || (/Macintosh/i.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
  const previous = useRef<Inbox | null>(null);
  const anchor = useRef<{ node: HTMLElement; top: number } | null>(null);
  useLayoutEffect(() => {
    previous.current = data;
    const saved = anchor.current;
    if (saved?.node.isConnected) window.scrollBy(0, saved.node.getBoundingClientRect().top - saved.top);
    anchor.current = null;
  }, [data]);
  const refresh = useCallback(async () => {
    const sequence = ++requestSequence.current;
    try {
      let result = await apiRequest<Inbox>("/api/web-notifications", { category });
      const old = previous.current;
      if (old?.items.length && result.next_before) {
        // Fill a gap when more than one page arrived between polls.
        while (result.next_before && result.next_before > old.items[0].id) {
          if (sequence !== requestSequence.current) return;
          const page = await apiRequest<Inbox>("/api/web-notifications", { category, before: result.next_before });
          if (page.next_before && page.next_before >= result.next_before) break;
          result = { ...result, ...mergeInbox(result, page) };
        }
        if (result.next_before) result = { ...result, ...mergeInbox(result, old) };
      }
      if (sequence !== requestSequence.current) return;
      const node = Array.from(document.querySelectorAll<HTMLElement>('.notifications-list > li'))
        .find(item => item.getBoundingClientRect().bottom > 0);
      if (node && window.scrollY > 0) anchor.current = { node, top: node.getBoundingClientRect().top };
      setData(result); setError('');
    }
    catch (e) { if (sequence === requestSequence.current) setError(e instanceof Error ? e.message : "Не удалось загрузить уведомления"); }
  }, [category]);
  useEffect(() => {
    void refresh();
    let alive = true;
    const syncPermission = () => {
      if (!supported() || document.hidden) return;
      setPermission(Notification.permission);
      void accountSubscription().then(sub => { if (alive) setSubscribed(Boolean(sub)); })
        .catch(() => { if (alive) setPushError("Не удалось проверить доступность"); });
    };
    syncPermission();
    const timer = window.setInterval(() => { if (!document.hidden && !mutating.current) void refresh(); }, 60000);
    window.addEventListener("focus", syncPermission);
    document.addEventListener("visibilitychange", syncPermission);
    return () => {
      alive = false;
      clearInterval(timer);
      window.removeEventListener("focus", syncPermission);
      document.removeEventListener("visibilitychange", syncPermission);
    };
  }, [refresh]);
  const togglePush = async () => {
    if (!supported() || pushBusy) return;
    setPushBusy(true); setPushError("");
    try {
      if (subscribed) {
        const sub = await accountSubscription();
        if (sub) await disconnectDevice(sub);
        setSubscribed(false); return;
      }
      // Permission is requested only from this explicit user gesture.
      if (Notification.permission === "denied") {
        setPermission("denied");
        throw new Error("Уведомления заблокированы в браузере. Разрешите их для f1hub.ru по инструкции ниже.");
      }
      const nextPermission = await Notification.requestPermission();
      setPermission(nextPermission);
      if (nextPermission !== "granted") throw new Error("Браузер не разрешил уведомления. Проверьте разрешения сайта по инструкции ниже.");
      try { await navigator.serviceWorker.register("/notifications-sw.js", { scope: "/" }); }
      catch { throw new Error("Не удалось запустить push-службу. Обновите страницу; если ошибка останется, переустановите приложение TurboTears."); }
      const reg = await navigator.serviceWorker.ready;
      const existing = await reg.pushManager.getSubscription();
      if (existing) {
        if (await accountSubscription()) { setSubscribed(true); return; }
        if (!window.confirm(translatePage("Заменить текущую подписку браузера? Уведомления на этом устройстве будут приходить только для вашего аккаунта."))) return;
        await existing.unsubscribe();
      }
      const sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(data!.push.public_key) });
      const keys = sub.toJSON().keys!;
      try { await apiRequest("/api/web-notifications/subscription", { endpoint:sub.endpoint,p256dh:keys.p256dh,auth:keys.auth }, "POST"); }
      catch (e) { await sub.unsubscribe(); throw e; }
      setSubscribed(true);
    } catch (e) { setPushError(e instanceof Error ? e.message : "Не удалось изменить подписку"); }
    finally { setPushBusy(false); }
  };
  const markRead = async () => {
    if (!data?.items.length || readBusy) return;
    mutating.current = true;
    setReadBusy(true); setReadError("");
    const sequence = ++requestSequence.current;
    const through_id = data.items[0].id;
    try {
      await apiRequest("/api/web-notifications/read", { through_id, category }, "POST");
      window.dispatchEvent(new Event(NOTIFICATIONS_CHANGED_EVENT));
      if (sequence !== requestSequence.current) return;
      const read_at = Date.now() / 1000;
      const updated = { ...data, unread: 0, items: data.items.map(item => ({ ...item, read_at: item.read_at ?? read_at })) };
      previous.current = updated;
      setData(updated);
      await refresh();
    }
    catch { if (sequence === requestSequence.current) setReadError("Не удалось отметить уведомления прочитанными. Попробуйте ещё раз."); }
    finally { mutating.current = false; setReadBusy(false); }
  };
  const more = async () => {
    if (!data?.next_before || moreBusy) return;
    const sequence = ++requestSequence.current;
    mutating.current = true;
    setMoreBusy(true); setMoreError("");
    try { const page = await apiRequest<Inbox>("/api/web-notifications", { before:data.next_before, category }); if (sequence === requestSequence.current) setData({ ...page, ...mergeInbox(data, page) }); }
    catch { if (sequence === requestSequence.current) setMoreError("Не удалось загрузить историю. Попробуйте ещё раз."); }
    finally { mutating.current = false; setMoreBusy(false); }
  };
  const visibleItems = groupNotifications(data?.items || []);
  const pushAvailable = supported();
  const pushStatus = !pushAvailable ? 'Недоступны в этом браузере'
    : permission === 'denied' ? 'Заблокированы браузером'
    : subscribed ? 'Включены на этом устройстве'
    : !data ? error ? 'Не удалось проверить доступность' : 'Проверяем доступность…'
    : !data.push.enabled ? 'Пока недоступны' : 'Выключены';
  return <div className="notifications-page">
    <BackButton />
    <header className="notifications-header">
      <h1>{translatePage("Уведомления")}</h1>
      <p>{translatePage("Результаты, прогнозы и события гоночного уик-энда.")}</p>
    </header>
    <div className="notifications-layout">
      <section className="notifications-inbox" aria-labelledby="notifications-inbox-heading">
        <div className="notifications-inbox-heading">
          <h2 id="notifications-inbox-heading">{translatePage("История событий")}</h2>
          {data && <span className="notifications-unread-count" role="status">{data.unread ? translatePage("Непрочитанных: {{0}}", [(data.unread)]) : translatePage("Всё прочитано")}</span>}
        </div>
        <div className="notifications-toolbar">
          <div className="notifications-filter">
            <label htmlFor="notifications-category">{translatePage("Тип уведомлений")}</label>
            <CustomSelect id="notifications-category" ariaLabel={translatePage("Тип уведомлений")} value={category} onChange={value => { if (category === String(value)) return; requestSequence.current++; setData(null); setError(''); setReadError(''); setMoreError(''); setCategory(String(value)); }} options={[
              { value: 'all', label: 'Все' }, { value: 'results', label: 'Результаты' },
              { value: 'predictions', label: 'Прогнозы' }, { value: 'voting', label: 'Голосования' },
              { value: 'reminders', label: 'Напоминания' }, { value: 'admin', label: 'Системные' },
            ]} />
          </div>
          {data && <button type="button" className="notifications-read" disabled={!data.unread || moreBusy || readBusy || !data.items.length} onClick={markRead}
            title={category === 'all' && data.items.length ? translatePage("Отметить все уведомления до {{0}} включительно", [(new Date(data.items[0].created_at * 1000).toLocaleString(interfaceLocale))]) : undefined}>
            {readBusy ? translatePage("Отмечаем…") : translatePage(category === 'all' ? 'Прочитать все' : 'Прочитать все в разделе')}
          </button>}
        </div>
        {error && <div className="notifications-feedback" role="alert"><p>{translatePage(error)}</p><button type="button" className="notifications-button" onClick={() => void refresh()}>{translatePage("Повторить загрузку")}</button></div>}
        {readError && <p className="notifications-feedback" role="alert">{readError}</p>}
        {!data ? !error && <div className="notifications-loading" role="status"><HomeIcon name="history" /><p>{translatePage("Загружаем уведомления…")}</p></div> : <>
          {!data.items.length && <div className="notifications-empty">
            <HomeIcon name="notifications" />
            <h3>{category === 'all' ? translatePage("Новых событий пока нет") : translatePage("В этой категории пока нет событий")}</h3>
            <p>{category === 'all' ? translatePage("Здесь появятся уведомления о гонках, прогнозах и голосованиях. Прошедшие события повторно не рассылаются.") : translatePage("Выберите другой тип уведомлений или вернитесь позже.")}</p>
          </div>}
          {visibleItems.length < data.items.length && <p className="notifications-note notifications-group-note">{translatePage("Повторные сообщения объединены.")}</p>}
          <ul className="notifications-list">
            {visibleItems.map(item => {
              const clock = item.reminder ? reminderClock(item.reminder, now) : null;
              const presentation = notificationBody(item.body, item.url);
              const body = clock ? reminderBody(presentation.body) : presentation.body;
              const long = body.length > 320;
              const preview = long ? body.slice(0, 320).trimEnd() + '…' : body;
              return <li key={item.id}><article className={`notification-item${item.read_at ? '' : ' is-unread'}`}>
                <Link className="notification-destination" to={item.url}>
                  <div className="notification-meta">
                    <time dateTime={new Date(item.created_at * 1000).toISOString()}>{new Date(item.created_at * 1000).toLocaleString(interfaceLocale, { day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit', year: 'numeric' })}</time>
                    {!item.read_at && <span className="notification-new">{translatePage("Не прочитано")}</span>}
                  </div>
                  {item.priority && <span className={`notification-priority priority-${item.priority}`}>{priorityNames[item.priority]}{translatePage(" приоритет")}</span>}
                  <h3>{clock && !item.reminder?.updated ? translatePage("Сессия уик-энда") : translatePage(item.title)}</h3>
                  {clock && <div className={`notification-clock phase-${clock.phase}`} aria-label={translatePage("Статус сессии")}><HomeIcon name="clock" /><strong>{translatePage(clock.label)}</strong>{clock.estimated && <small>{translatePage("По расписанию")}</small>}</div>}
                  <p className="notification-body">{preview}</p>
                  <span className="notification-open">{item.historical_snapshot ? translatePage("Актуальный результат") : clock ? translatePage("Расписание сессий") : translatePage("Открыть")}<HomeIcon name="chevronRight" /></span>
                </Link>
                {item.prediction_url && <Link className="notifications-button notification-prediction" to={item.prediction_url}>{translatePage('Сделать прогноз')}</Link>}
                {long && <details className="notification-full"><summary>{translatePage("Показать сообщение целиком")}</summary><p className="notification-body">{body}</p></details>}
                {item.copies > 1 && <p className="notifications-note">{translatePage("Объединено сообщений: ")}{item.copies}</p>}
                {presentation.uncertainPoints && <p className="notifications-warning">{translatePage("Очки в этом архивном сообщении не подтверждены. Проверьте актуальную классификацию по ссылке выше.")}</p>}
                {(item.historical_snapshot ?? /-results|^\/predictions|^\/voting/.test(item.url)) && <p className="notifications-note">{translatePage("Итог на момент отправки. После уточнения данных или пересчёта значения могли измениться.")}</p>}
              </article></li>;
            })}
          </ul>
          {moreError && <p className="notifications-feedback" role="alert">{moreError}</p>}
          {data.next_before && <button type="button" className="notifications-button notifications-more" disabled={moreBusy || readBusy} onClick={more}>{moreBusy ? translatePage("Загружаем историю…") : translatePage("Показать ещё")}</button>}
        </>}
      </section>
      <aside className="notifications-controls" aria-labelledby="notifications-push-heading">
        <div className="notifications-push-heading"><HomeIcon name="notifications" /><h2 id="notifications-push-heading">{translatePage("Push на устройстве")}</h2></div>
        <p className={`notifications-push-status${subscribed ? ' is-enabled' : ''}`} role="status">{translatePage(pushStatus)}</p>
        <p>{translatePage("Новые события, даже когда сайт закрыт. История уведомлений сохраняется отдельно.")}</p>
        <button type="button" className={`notifications-button${subscribed ? '' : ' notifications-primary'}`} disabled={pushBusy || !pushAvailable || (!subscribed && !data?.push.enabled)} onClick={togglePush}>{pushBusy ? translatePage("Сохраняем…") : subscribed ? translatePage("Отключить push") : translatePage("Включить push")}</button>
        {!pushAvailable ? <p className="notifications-note">{translatePage("В этом режиме браузера push недоступен. История уведомлений продолжает работать.")}</p>
          : data && !data.push.enabled && <p className="notifications-note">{translatePage("Push ещё не настроен на сервере.")}</p>}
        {pushError && <p className="notifications-feedback" role="alert">{pushError}</p>}
        {permission === 'denied' && <div className="notifications-help">
          <h3>{translatePage("Разрешите уведомления в браузере")}</h3>
          <p>{translatePage("На компьютере нажмите значок настроек слева от адреса f1hub.ru → «Разрешения для этого сайта» → «Уведомления» → «Разрешить». Затем обновите страницу.")}</p>
        </div>}
        {ios && !standalone && <div className="notifications-help">
          <h3>{translatePage("На iPhone нужно приложение")}</h3>
          <p>{translatePage("Откройте f1hub.ru в Safari → «Поделиться» → «На экран Домой» → «Добавить». Затем откройте TurboTears с новой иконки и вернитесь сюда.")}</p>
        </div>}
        {!ios && /Android/i.test(navigator.userAgent) && !standalone && <details className="notifications-install-guide">
          <summary>{translatePage("Как установить TurboTears")}</summary>
          <p>{translatePage("Chrome → меню ⋮ → Установить приложение или Добавить на главный экран.")}</p>
        </details>}
      </aside>
    </div>
  </div>;
}
