import { useEffect, useState } from 'react';
import { apiRequest } from '../helpers/api';
import { useLanguage } from '../helpers/language';
import './hub.css';

type Ticket = {
  id: number;
  state: string;
  category: string;
  name: string;
  telegram_id?: number;
  assigned?: number;
  revision: number;
  touched: number;
  unread: number;
};
type Box = {
  staff: boolean;
  team: { name: string; id: number }[];
  items: Ticket[];
  states: Record<string, string>;
  categories: Record<string, string>;
  more: boolean;
};
type Post = { id: number; staff: number; body: string; created: number; kind: string; file: boolean };
type Thread = { ticket: Ticket; posts: Post[]; more: boolean };
const endpoint = '/api/hub/tickets';
function Attachment({ url, staff }: { url: string; staff: boolean }) {
  const { t } = useLanguage();
  const [data, set] = useState<{ type: string; data: string }>();
  const [error, fail] = useState(false);
  if (data) {
    const src = 'data:' + data.type + ';base64,' + data.data;
    return (
      <a download={data.type === 'image/jpeg' ? 'support.jpg' : 'support.txt'} href={src}>
        {data.type === 'image/jpeg' ? <img src={src} alt={t('Вложение')} /> : t('Скачать файл')}
      </a>
    );
  }
  return (
    <button
      onClick={() =>
        apiRequest<{ type: string; data: string }>(url, { staff })
          .then(set)
          .catch(() => fail(true))
      }
    >
      {t(error ? 'Повторить' : 'Открыть вложение')}
    </button>
  );
}

export default function Tickets({ admin = false }: { admin?: boolean }) {
  const { t, locale } = useLanguage();
  const [staff, mode] = useState(admin);
  const [state, filter] = useState('open'),
    [category, choose] = useState(''),
    [q, search] = useState('');
  const [page, go] = useState(0),
    [revision, refresh] = useState(0);
  const [id, select] = useState<number>();
  const [before, older] = useState(0);
  const [box, setBox] = useState<Box>();
  const [thread, setThread] = useState<Thread>();
  const [error, fail] = useState(''),
    [loading, load] = useState(true);
  const [busy, lock] = useState(false);
  const [closing, close] = useState(false);
  const [nonce, renew] = useState(() => crypto.randomUUID());
  const date = (n: number) =>
    new Date(n * 1000).toLocaleString(locale, { dateStyle: 'short', timeStyle: 'short' });
  function open(next?: number) {
    select(next);
    older(0);
    setThread(undefined);
    close(false);
    renew(crypto.randomUUID());
    fail('');
  }
  function reset() {
    open();
    go(0);
  }
  useEffect(() => {
    let active = true;
    load(true);
    const timer = setTimeout(
      () =>
        Promise.all([
          staff && q
            ? apiRequest<Box>(endpoint + '/search', { state, category, q, page }, 'POST')
            : apiRequest<Box>(endpoint, { staff, state, category, page }),
          id ? apiRequest<Thread>(endpoint + '/' + id, { staff, before }) : undefined,
        ])
          .then(([list, conversation]) => {
            if (active) {
              setBox(list);
              setThread(conversation);
              fail('');
            }
          })
          .catch(() => {
            if (active) fail('Не удалось загрузить обращения');
          })
          .finally(() => {
            if (active) load(false);
          }),
      q ? 280 : 0,
    );
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [staff, state, category, q, page, id, before, revision]);
  const ticket = thread?.ticket;
  async function submit(action: string, form?: HTMLFormElement, assigned?: number) {
    if (busy) return;
    lock(true);
    fail('');
    try {
      const fields = form ? new FormData(form) : undefined;
      const file = fields?.get('file');
      let image = '';
      if (file instanceof File && file.size) {
        if (file.size > 1399996) {
          fail('Файл больше 1,4 МБ');
          return;
        }
        const bytes = new Uint8Array(await file.arrayBuffer());
        let binary = file.type === 'text/plain' ? 'TXT\0' : '';
        for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.slice(i, i + 8192));
        image = btoa(binary);
      }
      if (action === 'post' && !image && !String(fields?.get('body') || '').trim()) {
        fail('Добавьте текст или фото');
        return;
      }
      const data = await apiRequest<{ id: number }>(
        endpoint,
        {
          nonce,
          tid: id || 0,
          staff,
          action,
          assigned,
          category: fields?.get('category') || '',
          revision: ticket?.revision || 0,
          body: fields?.get('body') || '',
          image,
        },
        'POST',
      );
      open(data.id);
      refresh((n) => n + 1);
    } catch {
      fail('Сообщение не отправлено. Проверьте вложение и обновите обращение.');
    } finally {
      lock(false);
    }
  }
  return (
    <section className="tt-panel" aria-busy={loading || busy}>
      <div className="tt-row">
        <h2>
          {t(
            id === 0
              ? 'Новое обращение'
              : id
                ? 'История переписки'
                : staff
                  ? 'Управление обращениями'
                  : 'Мои обращения',
          )}
        </h2>
        {id !== undefined ? (
          <button disabled={busy} onClick={() => open()}>
            {t('Назад')}
          </button>
        ) : (
          <>
            {!staff && (
              <button className="tt-primary" onClick={() => open(0)}>
                {t('Новое обращение')}
              </button>
            )}
            {!admin && box?.staff && (
              <button
                onClick={() => {
                  mode(!staff);
                  filter('open');
                  setBox(undefined);
                  reset();
                }}
              >
                {t(staff ? 'Мои обращения' : 'Управление обращениями')}
              </button>
            )}
          </>
        )}
      </div>
      {id !== 0 && (
        <div className="tt-row">
          <button
            disabled={busy || loading}
            onClick={() => {
              older(0);
              refresh((n) => n + 1);
            }}
          >
            {t('Обновить')}
          </button>
        </div>
      )}
      {loading && <small role="status">{t('Загрузка…')}</small>}
      {error && (
        <div role="alert">
          {t(error)} <button onClick={() => refresh((n) => n + 1)}>{t('Обновить')}</button>
        </div>
      )}
      {box && id === undefined && (
        <>
          <div className="tt-row">
            <select
              aria-label={t('Статус')}
              value={state}
              onChange={(e) => {
                filter(e.target.value);
                go(0);
              }}
            >
              {Object.entries({
                open: 'Открытые',
                ...(staff ? { mine: 'Мои обращения' } : {}),
                ...box.states,
                all: 'Все',
              }).map(([v, k]) => (
                <option key={v} value={v}>
                  {t(k)}
                </option>
              ))}
            </select>
            <select
              aria-label={t('Категория')}
              value={category}
              onChange={(e) => {
                choose(e.target.value);
                go(0);
              }}
            >
              <option value="">{t('Все категории')}</option>
              {Object.entries(box.categories).map(([v, k]) => (
                <option key={v} value={v}>
                  {t(k)}
                </option>
              ))}
            </select>
            {staff && (
              <input
                type="search"
                aria-label={t('Поиск')}
                maxLength={80}
                placeholder={t('Имя, Telegram ID или номер обращения')}
                value={q}
                onChange={(e) => {
                  search(e.target.value);
                  go(0);
                }}
              />
            )}
          </div>
          {box.items.map((row) => (
            <button className="tt-list" key={row.id} onClick={() => open(row.id)}>
              <span>
                #{row.id} {staff && row.name} · {t(box.categories[row.category])}
              </span>
              <small>
                {t(box.states[row.state])} · {date(row.touched)} · {t('Непрочитанные')} {row.unread}
              </small>
            </button>
          ))}
          {!box.items.length && !loading && <p>{t('Обращений нет')}</p>}
          <div className="tt-row">
            {page > 0 && <button onClick={() => go(page - 1)}>{t('Назад')}</button>}
            {box.more && <button onClick={() => go(page + 1)}>{t('Далее')}</button>}
          </div>
        </>
      )}
      {box && ticket && thread && (
        <>
          <h3>
            #{id} {staff && ticket.name} · {t(box.categories[ticket.category])} · {t(box.states[ticket.state])}
          </h3>
          {staff && (
            <small>
              Telegram {ticket.telegram_id || '—'} · {t('Ответственный')}{' '}
              {box.team.find((m) => m.id === ticket.assigned)?.name || '—'}
            </small>
          )}
          {thread.more && (
            <button disabled={busy} onClick={() => older(thread.posts[0].id)}>
              {t('Ранее')}
            </button>
          )}
          {thread.posts.map((p) => (
            <article key={p.id} className={'tt-message' + (!!p.staff === staff ? ' mine' : '')}>
              <small>
                {t(
                  p.kind === 'assign'
                    ? 'Назначен ответственный'
                    : p.kind === 'close'
                      ? 'Обращение закрыто'
                      : p.staff
                        ? 'Поддержка'
                        : 'Пользователь',
                )}{' '}
                · {date(p.created)}
              </small>
              <p>{p.body}</p>
              {p.file && <Attachment url={endpoint + '/' + id + '/' + p.id} staff={staff} />}
            </article>
          ))}
          {!!before && (
            <button disabled={busy} onClick={() => older(0)}>
              {t('Последние сообщения')}
            </button>
          )}
          {staff && ticket.state !== 'closed' && (
            <div className="tt-row">
              <label>
                {t('Передать')}
                <select
                  disabled={busy}
                  value={ticket.assigned || ''}
                  onChange={(e) => void submit('assign', undefined, Number(e.target.value))}
                >
                  <option disabled value="">
                    —
                  </option>
                  {box.team.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.name}
                    </option>
                  ))}
                </select>
              </label>
              <button disabled={busy || !!before} onClick={() => close(!closing)}>
                {t(closing ? 'Отмена' : 'Закрыть обращение')}
              </button>
            </div>
          )}
          {ticket.state === 'closed' && !staff && <button onClick={() => open(0)}>{t('Новое обращение')}</button>}
        </>
      )}
      {box && (id === 0 || (ticket && ticket.state !== 'closed' && !before)) && (
        <form
          key={nonce + String(closing)}
          onSubmit={(e) => {
            e.preventDefault();
            void submit(closing ? 'close' : 'post', e.currentTarget);
          }}
        >
          <fieldset disabled={busy || loading}>
            {id === 0 && (
              <label>
                {t('Категория')}
                <select required name="category">
                  <option value="">—</option>
                  {Object.entries(box.categories).map(([v, k]) => (
                    <option key={v} value={v}>
                      {t(k)}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              {t(closing ? 'Причина закрытия (необязательно)' : 'Сообщение')}
              <textarea name="body" rows={4} maxLength={3000} />
            </label>
            {!closing && (
              <label>
                JPEG, PNG, WebP{staff ? ', TXT' : ''} ≤ 1.4 MB
                <input
                  name="file"
                  type="file"
                  accept={'image/jpeg,image/png,image/webp' + (staff ? ',text/plain' : '')}
                />
              </label>
            )}
            <small>{t('Не отправляйте пароли и коды входа.')}</small>
            <button className="tt-primary">
              {t(closing ? 'Подтвердить закрытие' : 'Отправить')} {ticket && '#' + id} {staff && ticket?.name}
            </button>
          </fieldset>
        </form>
      )}
    </section>
  );
}
