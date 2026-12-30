import { useLanguage as usePageLanguage } from '../../helpers/language';
import { SelectField } from '../../components/CustomSelect';
import { useEffect, useRef, useState } from 'react';
import { apiRequest } from '../../helpers/api';
import { PredictionRecovery } from './PredictionRecovery';
import './admin-control.css';

const labels:Record<string,string>={pending:'В очереди',sending:'Отправляется',retry:'Ожидает повтора',sent:'Принято сервисом',unknown:'Доставка не подтверждена',failed:'Ошибка',blocked:'Получатель недоступен',expired:'Срок истёк',cancelled:'Отменено'};
const facts:Record<string,string>={fastest_lap_driver:'лучший круг',first_retirement_driver:'первый сход',safety_car:'машина безопасности'};
type Operations={
  deliveries?: Record<'telegram' | 'webpush', { queued: number; sent: number; cancelled_preferences: number; cancelled_other: number; failed: number; unknown: number }>;
  sources?: { pirelli: { state: 'complete' | 'partial' | 'empty'; affected_rounds: number[]; oldest_age_seconds: number | null; errors_count: number }; cooldowns: Record<string, string> };
  disk_level?: 'ok' | 'warning' | 'critical';
  host?: { checked: number; redis_errors: number | null; certificate_days: number | null; http: { requests: number; cancelled: number; server_errors: number; p95_ms: number | null; upstream_header_p95_ms: number | null }; available_mb: number };
  worker_healthy:boolean;disk_free_bytes:number;forecasts:{pending:number;oldest:number|null};backups:{last_verified:number|null;pending_replication:number;last_replicated:number|null};jobs:{name:string;success_age_seconds?:number|null;last_success:number|null;error:string|null;overdue:boolean}[]};
type Summary={operations:Operations;as_of:number;counts:Record<string,number>;oldest_pending:number|null;recoveries:Record<string,number>;push_configured:boolean;incomplete:{season:number;round:number;event_name:string;missing:string[]}[]};
type Delivery={event_key:string;recipient:number;channel:string;status:string;attempts:number;next_attempt:number;updated:number;message_id:number|null;error:string|null;expires:number};
const date = (value: number) => new Date(value * 1000).toLocaleString('ru-RU');
type RecoveryTarget = { season: number; round: number };
const nextSteps: Record<string, string> = {
  failed: 'Проверьте соединение с сервисом и журнал отправки.',
  retry: 'Дождитесь следующей попытки.',
  blocked: 'Проверьте доступ к боту или подписку на push.',
  unknown: 'Сверьте отправку с сервисом перед повтором.',
};
function deliveryAdvice(row: Delivery) {
  const error = row.error ?? '';
  const code = error.split(':', 1)[0];
  if (code === 'telegram_forbidden') return row.recipient > 0
    ? 'Для новых рассылок пользователь может разблокировать бота и отправить /start.'
    : 'Проверьте, что бот состоит в чате и может отправлять сообщения.';
  if (code === 'telegram_bad_request') return 'Проверьте параметры сообщения и адресата в Telegram.';
  if (code === 'subscription_expired') return 'Подписка истекла. Пользователь может снова включить уведомления в браузере.';
  if (code === 'invalid_subscription') return 'Попросите пользователя заново включить уведомления в браузере.';
  if (code === 'push_not_configured') return 'Проверьте настройки Web Push на сервере.';
  if (row.status === 'retry' || row.status === 'unknown') return nextSteps[row.status];
  if (code === 'push_rate_limited' || code === 'rate_limited') return 'Сервис ограничил частоту отправки. Проверьте лимиты рассылки.';
  if (code === 'push_request_failed') {
    switch (error.match(/^push_request_failed: HTTP (\d{3})/)?.[1]) {
      case '401':
      case '403': return 'Проверьте ключи VAPID и контактный адрес отправителя.';
      case '413': return 'Сократите текст и размер данных уведомления.';
      case '400': return 'Проверьте формат уведомления и ключи подписки.';
      default: return 'Проверьте ответ push-сервиса и настройки подписки.';
    }
  }
  return nextSteps[row.status];
}

const metrics = [
  ['failed', 'Ошибки', 'За 7 дней'],
  ['unknown', 'Не подтверждено', 'За 7 дней'],
  ['blocked', 'Получатель недоступен', 'За 7 дней'],
  ['retry', 'Ждут повтора', 'Вся очередь'],
  ['pending', 'В очереди', 'Вся очередь'],
] as const;

export function AdminControl({ mode, target, locked, onNavigate, onBusy }: { mode: 'delivery' | 'recovery'; target?: RecoveryTarget; locked: boolean; onNavigate: (section: string, target?: RecoveryTarget) => void; onBusy: (busy: boolean) => void }){
  const { t: translatePage } = usePageLanguage();
  const deliveryHeading = useRef<HTMLHeadingElement>(null);
  const [summary,setSummary]=useState<Summary|null>(null);
  const [rows,setRows]=useState<{items:Delivery[];has_more:boolean}|null>(null);
  const [channel,setChannel]=useState('all');const [status,setStatus]=useState('attention');
  const [offset,setOffset]=useState(0);const [refresh,setRefresh]=useState(0);
  const [error,setError]=useState('');
  const [loaded,setLoaded]=useState('');
  const key=`${channel}:${status}:${offset}:${refresh}`;
  useEffect(()=>{
    let active=true;
    Promise.all([apiRequest<Summary>('/api/admin/tools/control'),mode==='delivery'?apiRequest<{items:Delivery[];has_more:boolean}>('/api/admin/tools/control/deliveries',{channel,status,offset}):Promise.resolve({items:[],has_more:false})])
      .then(([info,items])=>{if(active){setSummary(info);setRows(items);setError('');setLoaded(key);}})
      .catch(e=>{if(active){setError(e instanceof Error?e.message:String(e));setLoaded(key);}});
    return()=>{active=false;};
  },[channel,status,offset,refresh,key,mode]);
  const busy=loaded!==key;
  const groups = Object.values((rows?.items || []).reduce<Record<string, Delivery[]>>((result, row) => {
    const groupKey = `${row.channel}:${row.event_key}:${row.status}`;
    (result[groupKey] ||= []).push(row);
    return result;
  }, {}));
  return <section className="admin-control admin-tools"><header><div>{mode==='recovery'?<span>{translatePage("Полнота результатов")}</span>:<small>{summary ? translatePage("Обновлено: {{0}}", [(date(summary.as_of))]) : translatePage("Состояние доставки")}</small>}</div><button disabled={busy} onClick={()=>setRefresh(v=>v+1)}>{busy?translatePage("Обновляем…"):translatePage("Обновить сводку")}</button></header>
    {error&&<p role="alert">{translatePage(error)}</p>}{busy&&<p role="status">{translatePage("Обновляю данные…")}</p>}
    {mode === 'recovery' ? <>
      {!busy && !error && summary && <details open={summary.incomplete.length > 0}>
        <summary>{translatePage("Неполные этапы: ")}{summary.incomplete.length}</summary>
        {summary.incomplete.length ? <ul className="admin-task-list">{summary.incomplete.map(r => <li key={`${r.season}:${r.round}`}>
          <div><strong>{r.event_name} · {r.season}{translatePage(", этап ")}{r.round}</strong><p>{translatePage("Нет данных: ")}{r.missing.map(k => facts[k] || k).join(', ')}.</p></div>
          <button type="button" disabled={locked || (target?.season === r.season && target.round === r.round)}
            onClick={() => onNavigate('recovery', r)}>{target?.season === r.season && target.round === r.round ? translatePage("Этап открыт") : translatePage("Открыть проверку")}</button>
        </li>)}</ul> : <p>{translatePage("Неполных этапов в загруженном списке нет.")}</p>}
      </details>}
      <PredictionRecovery key={target ? `${target.season}:${target.round}` : 'current'} initialSeason={target?.season} initialRound={target?.round} onBusy={onBusy} />
    </> : <>
      <h3 ref={deliveryHeading} className="control-queue-heading" tabIndex={-1}>{status === 'attention' ? translatePage("Требует внимания") : translatePage("Журнал доставки")}</h3>
      <div className="control-filters"><label>{translatePage("Канал")}<SelectField value={channel} onChange={e=>{setChannel(e);setOffset(0);}}><option value="all">{translatePage("Все каналы")}</option><option value="telegram">Telegram</option><option value="webpush">Web Push</option></SelectField></label><label>{translatePage("Статус")}<SelectField value={status} onChange={e=>{setStatus(e);setOffset(0);}}><option value="attention">{translatePage("Требуют внимания")}</option><option value="all">{translatePage("Все")}</option>{Object.entries(labels).map(([v,label])=><option key={v} value={v}>{translatePage(label)}</option>)}</SelectField></label></div>
      <small>{status === 'attention'
        ? translatePage('Ошибки, повторы и неподтверждённые отправки за всё время. Для просмотра блокировок выберите статус «Получатель недоступен».')
        : translatePage("Журнал за всё время · фильтры действуют на этот список")}</small>
      {!busy&&!error&&rows?.items.length===0&&<p>{translatePage("По выбранным фильтрам заданий нет.")}</p>}
      {!busy && !error && groups.map(group => {
        const first = group[0];
        const id = `${first.channel}:${first.event_key}:${first.status}`;
        const channelName = first.channel === 'webpush' ? 'Web Push' : 'Telegram';
        const cards = group.map(row => <article className={`control-job control-${row.status}`} key={row.recipient}>
          <header className="control-delivery-heading"><strong>{translatePage(labels[row.status] || row.status)} · {channelName}</strong><span>{translatePage("Статус от ")}{date(row.updated)}</span></header>
          {nextSteps[row.status] && <p>{row.error && <>{translatePage("Код сбоя: ")}<code className="control-error-code">{row.error}</code>. </>}{translatePage(deliveryAdvice(row))} {row.status === 'retry' && row.next_attempt > 0 && <>{translatePage("Следующая попытка: ")}{date(row.next_attempt)}.</>}</p>}
          <details><summary>{translatePage("Технические сведения")}</summary>
            <code>{row.event_key}</code>
            <p>{row.channel === 'webpush' ? translatePage("ID подписки") : translatePage("ID чата")}: {row.recipient}{translatePage(" · попыток: ")}{row.attempts}{translatePage(" · ID сообщения: ")}{row.message_id ?? '—'}</p>
            <p>{translatePage("Срок: ")}{date(row.expires)}</p>
          </details>
        </article>);
        return group.length === 1
          ? <div key={id}>{cards}</div>
          : <details className="control-job-group" key={id}><summary>{translatePage(labels[first.status])} · {channelName} · {group.length}{translatePage(" получателей на странице")}</summary><code>{first.event_key}</code>{cards}</details>;
      })}
      <footer><button disabled={busy||offset===0} onClick={()=>setOffset(v=>Math.max(0,v-50))}>{translatePage("Назад")}</button><span>{translatePage("Страница ")}{offset/50+1}</span><button disabled={busy||!!error||!rows?.has_more} onClick={()=>setOffset(v=>v+50)}>{translatePage("Далее")}</button></footer>
      {summary && <details className="control-job">
        <summary>{translatePage("Сводка по всем каналам")}</summary>
        {summary.operations.deliveries && Object.entries(summary.operations.deliveries).map(([name, counts]) => (
          <div key={name}>
            <strong>{name === 'telegram' ? 'Telegram' : 'Web Push'}</strong>
            <p>{translatePage('В очереди сейчас {{0}}. За 7 дней сервис принял {{1}}, отменено настройками {{2}}, прочих отмен {{3}}, ошибок {{4}}, без подтверждения {{5}}.', [
              counts.queued, counts.sent, counts.cancelled_preferences, counts.cancelled_other, counts.failed, counts.unknown,
            ])}</p>
          </div>
        ))}
        <div className="control-metrics">{metrics.map(([value, label, period]) => <button type="button" key={value} aria-pressed={status === value} onClick={() => {
          setStatus(value);
          setOffset(0);
          deliveryHeading.current?.focus();
        }}><strong>{summary.counts[value] || 0}</strong><span>{translatePage(label)}</span><small>{translatePage(period)}</small></button>)}</div>
      </details>}
      {summary && <details className="control-job" open={Boolean(summary.operations.disk_level && summary.operations.disk_level !== 'ok') || !summary.operations.worker_healthy || summary.operations.jobs.some(job => job.error || job.overdue) || !summary.operations.backups.last_verified}>
        <summary>{translatePage("Состояние сервера и резервных копий")}</summary>
        <p>{translatePage("Фоновые задачи: ")}{summary.operations.worker_healthy ? translatePage("работают") : translatePage("нет свежего сигнала")}{translatePage(". Расчётов в очереди: ")}{summary.operations.forecasts.pending}.</p>
        <p>{translatePage("Свободно на диске: ")}{(summary.operations.disk_free_bytes / 1024 ** 3).toFixed(1)}{translatePage(" ГБ. Резервная копия проверена: ")}{summary.operations.backups.last_verified ? date(summary.operations.backups.last_verified) : translatePage("ещё не проверялась")}.</p>
        <p>{translatePage("Ожидают переноса на ПК: ")}{summary.operations.backups.pending_replication}{translatePage(". Последний перенос: ")}{summary.operations.backups.last_replicated ? date(summary.operations.backups.last_replicated) : translatePage("ещё не подтверждён")}.</p>
        {summary.operations.disk_level && summary.operations.disk_level !== 'ok' && <p role="alert">{translatePage(summary.operations.disk_level === 'critical' ? 'Критически мало места на диске' : 'Мало места на диске')}</p>}
        {summary.operations.sources && <div role="status">
          <p>Pirelli · {translatePage(({ complete: 'Данные обновлены', partial: 'Часть данных уточняется', empty: 'Нет данных' })[summary.operations.sources.pirelli.state])}
            {summary.operations.sources.pirelli.oldest_age_seconds != null && <> · {translatePage('Самые старые данные получены {{0}} ч назад', [Math.floor(summary.operations.sources.pirelli.oldest_age_seconds / 3600)])}</>}
          </p>
          {!!summary.operations.sources.pirelli.affected_rounds.length && <p>{translatePage('Этапы с неполными данными')} · {summary.operations.sources.pirelli.affected_rounds.join(', ')}</p>}
          {Object.entries(summary.operations.sources.cooldowns).map(([source, until]) => <p key={source}>{source} · {translatePage('Пауза до {{0}}', [new Date(until).toLocaleString()])}</p>)}
        </div>}
        {summary.operations.host && <details>
          <summary>{translatePage('Измерения сервера')} · {date(summary.operations.host.checked)}</summary>
          {summary.as_of - summary.operations.host.checked > 900 && <p role="alert">{translatePage("Измерения устарели")}</p>}
          <p>{translatePage('Память доступна, МБ')} · {summary.operations.host.available_mb}</p>
          <p>{translatePage('Дней до истечения сертификата')} · {summary.operations.host.certificate_days ?? '—'}</p>
          <p>{translatePage('Новые ошибки Redis')} · {summary.operations.host.redis_errors ?? '—'}</p>
          <p>HTTP · {summary.operations.host.http.requests} / 5 min · 499 × {summary.operations.host.http.cancelled} · 5xx × {summary.operations.host.http.server_errors} · p95 {summary.operations.host.http.p95_ms ?? '—'} ms · upstream header p95 {summary.operations.host.http.upstream_header_p95_ms ?? '—'} ms</p>
        </details>}
        <p>Push: {summary.push_configured ? translatePage("ключи настроены") : translatePage("ключи не настроены")}. {summary.oldest_pending ? translatePage("Самое старое задание: {{0}}.", [(date(summary.oldest_pending))]) : translatePage("Ожидающих заданий нет.")}</p>
        <details><summary>{translatePage("Выполнение задач")}</summary>{summary.operations.jobs.map(job => <p key={job.name}><code>{job.name}</code> {job.last_success ? date(job.last_success) : translatePage("ожидает первого запуска")}{job.success_age_seconds != null && <> · {translatePage('Прошло минут {{0}}', [Math.floor(job.success_age_seconds / 60)])}</>}{job.error ? translatePage(" · ошибка выполнения") : ''}{job.overdue ? translatePage(" · просрочено") : ''}</p>)}</details>
      </details>}
      {summary && summary.incomplete.length > 0 && <div><button type="button" onClick={() => onNavigate('recovery')}>{translatePage("Проверить неполные этапы (")}{summary.incomplete.length})</button></div>}
    </>}
  </section>;
}
