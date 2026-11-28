import { useLanguage as usePageLanguage } from '../../helpers/language';
import { SelectField } from '../../components/CustomSelect';
import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { apiRequest } from "../../helpers/api";
import "./admin-tools.css";

const base = "/api/admin/tools";
const message = (e: unknown) => e instanceof Error ? e.message : "Ошибка запроса";
type Person = { id: number; display_name: string | null; telegram_username: string | null };
type Preview = { id: string; count: number; devices: number; sample: Person[]; push_enabled: boolean };
type Batch = { id: string; actor_id: number; title: string; body: string; url: string; created_at: number; sent_at: number | null; audience: number; recipients: number; queued: number; read_count: number };
const segments = {
  selected: 'Конкретные пользователи', admins: 'Администраторы', active: 'Активные за 30 дней',
  inactive: 'Неактивные 30 дней', all: 'Все получатели сайта',
};
const blank = { title: "", body: "", url: "/notifications", segment: "selected", user_ids: "", driver: "", push: false };

export function AdminNotifications({ adminId }: { adminId?: number }) {
  const { t: translatePage, locale: interfaceLocale } = usePageLanguage();
  const [view, setView] = useState<"compose" | "history">("compose");
  const [form, setForm] = useState(blank);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [confirmation, setConfirmation] = useState("");
  const [history, setHistory] = useState<Batch[] | null>(null);
  const [search, setSearch] = useState("");
  const [people, setPeople] = useState<Person[]>([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const load = useCallback(async () => setHistory((await apiRequest<{ items: Batch[] }>(`${base}/notifications`)).items), []);
  useEffect(() => { if (view === "history") void load().catch(e => setError(message(e))); }, [view, load]);
  const edit = (patch: Partial<typeof blank>) => { setForm(v => ({ ...v, ...patch })); setPreview(null); setConfirmation(""); setNotice(""); };
  const run = async (fn: () => Promise<void>) => {
    setBusy(true); setError("");
    try { await fn(); } catch (e) { setError(message(e)); } finally { setBusy(false); }
  };
  const prepare = () => void run(async () => {
    setPreview(null); setConfirmation(""); setNotice("");
    setPreview(await apiRequest<Preview>(`${base}/notifications/preview`, form, "POST"));
  });
  const send = () => void run(async () => {
    if (!preview) return;
    const result = await apiRequest<{ recipients: number; queued: number; already_sent: boolean }>(`${base}/notifications/${preview.id}/send`, { confirmation }, "POST");
    setNotice(`${result.already_sent ? "Этот запрос уже выполнен. " : ""}В историю записано: ${result.recipients}. Push поставлено в очередь: ${result.queued}.`);
    setPreview(null); setConfirmation(""); setForm(blank); setView("history");
  });
  return <section className="admin-chart-card admin-tools"><nav className="admin-inline-actions admin-subnav" aria-label={translatePage("Рассылки сайта")}>
      <button type="button" disabled={busy} aria-pressed={view === "compose"} onClick={() => { setError(""); setView("compose"); }}>{translatePage("Новая рассылка")}</button>
      <button type="button" disabled={busy} aria-pressed={view === "history"} onClick={() => { setError(""); setView("history"); }}>{translatePage("История")}</button>
    </nav>
    {error && <p role="alert" className="admin-notice error">{translatePage(error)}</p>}{notice && <p role="status">{translatePage(notice)}</p>}
    {view === "compose" && <fieldset disabled={busy}>
      {!preview && <><p>{translatePage("До 1000 получателей из числа пользователей, открывавших уведомления сайта. Push можно подключить к рассылке.")}</p>
      <div className="at-columns">
      <div className="at-fields"><label>{translatePage("Аудитория")}<SelectField value={form.segment} onChange={e => edit({ segment: e })}>
        {Object.entries(segments).map(([value, label]) => <option key={value} value={value}>{translatePage(label)}</option>)}
      </SelectField></label>
      {form.segment === "selected" && <><label>{translatePage("Поиск пользователя")}<input value={search} onChange={e => setSearch(e.target.value)} placeholder={translatePage("Имя, email или Telegram")} /></label>
        <button onClick={() => void run(async () => setPeople((await apiRequest<{ items: Person[] }>("/api/admin/users", { search, page_size: 10 })).items))}>{translatePage("Найти")}</button>
        <div className="at-actions">{people.map(p => <button key={p.id} onClick={() => edit({ user_ids: [...new Set([...form.user_ids.split(/[,\s]+/).filter(Boolean), String(p.id)])].join(", ") })}>+ #{p.id} · {p.display_name || p.telegram_username || translatePage("Без имени")}</button>)}</div>
        <label>{translatePage("Внутренние ID, не Telegram ID")}<input value={form.user_ids} onChange={e => edit({ user_ids: e.target.value })} placeholder="12, 34" /></label>
        <button disabled={!adminId} onClick={() => edit({ user_ids: String(adminId), segment: "selected" })}>{translatePage("Выбрать только мой аккаунт")}</button></>}
      <label>{translatePage("Пилот в избранном — дополнительно")}<input value={form.driver} maxLength={3} placeholder={translatePage("LEC; пусто — любой")} onChange={e => edit({ driver: e.target.value.toUpperCase() })} /></label>
      <label className="at-check"><input type="checkbox" checked={form.push} onChange={e => edit({ push: e.target.checked })} />{translatePage("Также отправить push на подписанные устройства")}</label></div>
      <div className="at-fields"><label>{translatePage("Заголовок")}<input value={form.title} maxLength={120} onChange={e => edit({ title: e.target.value })} /></label>
        <label>{translatePage("Текст")}<textarea rows={7} value={form.body} maxLength={1500} onChange={e => edit({ body: e.target.value })} /></label><small>{form.body.length}{translatePage("/1500 · обычный текст, без HTML")}</small>
        <label>{translatePage("Переход внутри сайта")}<input value={form.url} onChange={e => edit({ url: e.target.value })} placeholder="/predictions" /></label>
      </div>
    </div><button className="admin-primary-action" disabled={!form.title.trim() || !form.body.trim()} onClick={prepare}>{translatePage("Проверить аудиторию")}</button></>}
    {preview && <article className="at-confirm"><h3>{translatePage("Проверьте перед отправкой")}</h3>
      <p><strong>{segments[form.segment as keyof typeof segments]}</strong>{form.driver && translatePage(" · пилот {{0}}", [(form.driver)])}</p>
      <dl className="admin-review-metrics">
        <div><dt>{translatePage("Получатели")}</dt><dd>{preview.count}</dd></div>
        <div><dt>Push</dt><dd>{form.push ? translatePage("{{0}} устройств", [(preview.devices)]) : translatePage("Выключен")}</dd></div>
      </dl>
      <div className="admin-message-preview"><h4>{translatePage(form.title)}</h4><p>{form.body}</p><small>{translatePage("Переход: ")}{form.url}</small></div>
      <p>{translatePage("Список зафиксирован на час. Изменение формы сбросит подтверждение. Архивные аккаунты и ушедшие получатели исключаются при отправке.")}</p>
      {preview.sample.length > 0 && <p>{translatePage("Первые ")}{preview.sample.length}: {preview.sample.map(p => `#${p.id} ${p.display_name || p.telegram_username || ""}`).join(", ")}</p>}
      {form.push && !preview.push_enabled && <p role="alert">{translatePage("Push не настроен. Отключите его и проверьте аудиторию заново.")}</p>}
      <label>{translatePage("Для реальной отправки введите ОТПРАВИТЬ")}<input value={confirmation} onChange={e => setConfirmation(e.target.value)} autoComplete="off" /></label>
      <div className="admin-inline-actions">
        <button type="button" onClick={() => { setPreview(null); setConfirmation(""); setError(""); }}>{translatePage("Вернуться к редактированию")}</button>
        <button type="button" className="admin-primary-action" disabled={confirmation !== "ОТПРАВИТЬ" || !preview.count || (form.push && !preview.push_enabled)} onClick={send}>{translatePage("Отправить ")}{preview.count}{translatePage(" получателям")}</button>
      </div>
    </article>}</fieldset>}
    {view === "history" && <><header><h3>{translatePage("Последние 50 проверок и отправок")}</h3><button disabled={busy} onClick={() => void run(load)}>{translatePage("Обновить")}</button></header>
    <p>{translatePage("Повтор запроса не создаёт дубликаты. Новая проверка — независимая отправка. Очередь push не означает доставку.")}</p>
    {history === null && !error && <p role="status">{translatePage("Загружаем историю…")}</p>}
    {history?.length === 0 && <p>{translatePage("Пока нет отправок")}</p>}
    <div className="at-history">{history?.map(b => <article key={b.id}><h4>{translatePage(b.title)}</h4><small>{new Date(b.created_at * 1000).toLocaleString(interfaceLocale)}{translatePage(" · автор #")}{b.actor_id}</small>
      <p>{b.sent_at ? translatePage("Записано в уведомления: {{0}} · push поставлено в очередь: {{1}} · отмечено прочитанным: {{2}}", [(b.recipients), (b.queued), (b.read_count)]) : translatePage("Проверка аудитории: {{0}}. Не отправлено.", [(b.audience)])}</p>
      <details><summary>{translatePage("Текст и ссылка")}</summary><p>{b.body}</p><code>{b.url}</code></details></article>)}</div></>}
  </section>;
}

export function AdminToolDirectory() {
  const { t: translatePage } = usePageLanguage();
  return <section className="admin-chart-card admin-tools" aria-label={translatePage("Быстрые переходы")}>
    <ul className="admin-tool-links">
      <li><Link to="/admin?section=control">{translatePage("Сообщение не дошло")}</Link><p>{translatePage("Выберите канал и проверьте статус задания. В боте используйте ")}<code>/check_broadcast</code>.</p></li>
      <li><Link to="/admin?section=recovery">{translatePage("В результатах не хватает факта")}</Link><p>{translatePage("Откройте нужный этап и запустите проверку. В боте доступна команда ")}<code>/check_results</code>.</p></li>
      <li><Link to="/prediction-analytics">{translatePage("Проверить математический прогноз")}</Link><p>{translatePage("Версии модели, вероятности и сравнение с результатами.")}</p></li>
      <li><Link to="/notifications">{translatePage("Получать уведомления об ошибках")}</Link><p>{translatePage("Откройте уведомления и настройте push на текущем устройстве.")}</p></li>
    </ul>
  </section>;
}
