import { Receipt } from './PredictionBets';
import type { Tickets } from './betting';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useEffect, useRef, useState } from "react";
import {CoinRules} from '../../components/CoinRules'
import type {Award} from '../../components/coins'
import { apiRequest } from "../../helpers/api";
import "./personal-review.css";
import { ShareButton } from '../../components/ShareButton';
import { confirmedFactsNote, localDateTime, optionalNumber, resultStatus } from '../../helpers/presentation';
import type { TitleAnswers } from './championship';
import { HomeIcon } from '../index/HomeIcon';
import { DriverPortrait } from '../../components/DriverPortrait';
import { homeTeamIdentity } from '../index/team-identity';
import '../index/home-team-colors.css';

type Item = { key: string; label: string; predicted: string | number | null; actual: string | number | string[] | null;
  position: number | null; points: number | null; maximum: number; status: string; reason: string;
  rule: { exact: number; offsets: number[] } };
type RaceFacts = { source: string; note?: string; fastest_lap?: {driver: string; lap: number; seconds: number};
  first_retirement_drivers?: string[]; retirement_order_method?: string;
  championship?: { confirmed: boolean; drivers: string | null; constructors: string | null };
  laps?: {driver: string; lap: number; seconds: number}[];
  retirements?: {driver: string; status: string; laps: number | null; time: string | null}[];
  retirement_order_confirmed?: boolean; safety_car?: number | null;
  safety_events?: {type: string; time: string; status: string}[] };
type Review = { bets?:Tickets; coins?:Award; event_name: string; points: number | null; max_points: number | null; complete: boolean; items: Item[]; race_facts?: RaceFacts | null; championship?: TitleAnswers | null };
function lapTime(seconds: number) {
  return `${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(3).padStart(6, "0")}`;
}
const statuses: Record<string,string> = { exact: "Угадано", partial: "Частично", miss: "Не угадано", unavailable: "Ожидаем данные", unknown: "Нет разбивки" };
const filters = [{key: 'exact', label: 'Угадано'}, {key: 'partial', label: 'Частично'},
  {key: 'miss', label: 'Не угадано'}, {key: 'waiting', label: 'Ожидают данных'}, {key: 'unknown', label: 'Нет разбивки'}];
function StatusIcon({ status }: {status: string}) {
  const paths: Record<string,string> = {exact: 'm5 12 4 4L19 6', partial: 'M5 9h14M5 15h14', miss: 'm6 6 12 12M6 18 18 6', waiting: 'M12 5v7l4 2', unavailable: 'M12 5v7l4 2', unknown: 'M5 12h14'};
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[status] || paths.unknown} /></svg>;
}
type ReviewDriver = {code: string; name: string; constructorName?: string; imageUrl?: string};
function ReviewValue({ itemKey, answer, drivers, season }: {itemKey: string; answer: Item['actual']; drivers: Record<string,ReviewDriver>; season: number}) {
  const names = Object.fromEntries(Object.entries(drivers).map(([code, driver]) => [code, driver.name]));
  if (Array.isArray(answer)) return <span className="review-driver-group">{answer.map((code, index) => <ReviewValue key={`${code}:${index}`} itemKey={itemKey} answer={code} drivers={drivers} season={season} />)}</span>;
  const code = typeof answer === 'string' ? answer.toUpperCase() : '';
  if (itemKey.endsWith('_driver') && /^[A-Z]{3}$/.test(code)) {
    const driver = drivers[code];
    return <span className="review-driver" data-team={driver?.constructorName ? homeTeamIdentity('',driver.constructorName) : undefined}>
      <DriverPortrait key={`${season}:${code}:${driver?.imageUrl || ''}`} code={code} name={driver?.name || code} season={season} src={driver?.imageUrl} />
      <span className="review-driver-copy"><strong>{value(itemKey, answer, names)}</strong>{driver?.constructorName && <small>{driver.constructorName}</small>}</span>
    </span>;
  }
  return <strong className="review-plain-value">{value(itemKey,answer,names)}</strong>;
}
function matchesFilter(status: string, filter: string) {
  return filter === 'all' || (filter === 'waiting' ? status === 'unavailable' : status === filter);
}
function value(key: string, v: string | number | string[] | null, names: Record<string, string>): string {
  if (v == null || v === "") return "—";
  if (Array.isArray(v)) return v.map(code => value(key, code, names)).join(" · ");
  if (key === "safety_car") return Number(v) ? "Да" : "Нет";
  const code = String(v);
  return names[code.toUpperCase()] ? `${names[code.toUpperCase()]} (${code})` : code;
}

export function PersonalReview({ season, round, participant, onClose }: { participant?: {user_id: number; display_name: string}; season: number; round: number; onClose: () => void }) {
  const { t: translatePage } = usePageLanguage();
  const dialog = useRef<HTMLDialogElement>(null);
  const motion = useRef<Animation | null>(null);
  const closing = useRef(false);
  const firstOpen = useRef(true);
  const close = () => {
    const element = dialog.current;
    if (!element?.open || closing.current) return;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { onClose(); return; }
    closing.current = true;
    const style = getComputedStyle(element);
    const from = {transform: style.transform, opacity: style.opacity};
    motion.current?.cancel();
    const sheet = window.matchMedia('(max-width: 699px)').matches;
    const animation = element.animate([from, {transform: sheet ? 'translateY(100%)' : 'translateY(12px)',opacity: 0}], {duration: 180,easing: 'cubic-bezier(.4,0,1,1)',fill: 'forwards'});
    motion.current = animation;
    animation.onfinish = onClose;
  };
  useEffect(() => {
    const root = document.documentElement;
    const previousOverflow = root.style.overflow;
    root.style.overflow = 'hidden';
    return () => { motion.current?.cancel(); root.style.overflow = previousOverflow; };
  }, []);
  const [resultState, setResult] = useState<{ key: string; data?: Review; error?: string }>({ key: '' });
  const [drivers, setDrivers] = useState<Record<string,ReviewDriver>>({});
  const driverNames = Object.fromEntries(Object.entries(drivers).map(([code, driver]) => [code, driver.name]));
  const [attempt, setAttempt] = useState(0);
  const [filter, setFilter] = useState('all');
  const requestKey = `${season}:${round}:${attempt}`;
  const result: { data?: Review; error?: string } = resultState.key === requestKey ? resultState : {};
  useEffect(() => {
    const element = dialog.current;
    const previous = document.activeElement as HTMLElement | null;
    element?.showModal();
    if (element && firstOpen.current && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      const sheet = window.matchMedia('(max-width: 699px)').matches;
      motion.current = element.animate([{transform: sheet ? 'translateY(100%)' : 'translateY(12px)',opacity: 0}, {transform: 'translateY(0)',opacity: 1}], {duration: sheet ? 320 : 220,easing: 'cubic-bezier(.16,1,.3,1)'});
    }
    firstOpen.current = false;
    let active = true;
    apiRequest<Review>(`/api/predictions/${participant ? "shared/"+participant.user_id : "mine"}/${season}/${round}`).then(data => { if (active) setResult({ key: requestKey, data }); })
      .catch(error => { if (active) setResult({ key: requestKey, error: error instanceof Error ? error.message : "Не удалось загрузить прогноз" }); });
    apiRequest<{drivers?: ReviewDriver[]}>('/api/drivers', {season})
      .then(data => { if (active) setDrivers(Object.fromEntries((data.drivers || []).filter(driver => driver.code && driver.name).map(driver => [driver.code.toUpperCase(), {...driver, name: driver.name.trim()}]))); })
      .catch(() => { if (active) setDrivers({}); });
    return () => { active = false; element?.close(); previous?.focus(); };
  }, [season, round, requestKey, participant]);
  const items = result.data?.items ?? [];
  const visibleItems = items.filter(item => matchesFilter(item.status, filter));
  return <dialog ref={dialog} className="personal-review" aria-labelledby="personal-review-title" onCancel={event => { event.preventDefault(); close(); }} onClick={event => { if (event.target === event.currentTarget) { const rect = event.currentTarget.getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close(); } }}>
    <header className="review-dialog-header"><div className="review-window-title"><span className="review-window-icon" aria-hidden="true"><HomeIcon name="predictions" /></span><div><small className="review-eyebrow">{translatePage("Личный разбор · ")}{season}{translatePage(" · этап ")}{round}</small><h2 id="personal-review-title">{participant?.display_name ?? translatePage("Мой прогноз")}</h2></div></div><button className="review-close" type="button" autoFocus onClick={close} aria-label={translatePage("Закрыть разбор прогноза")}><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18" /></svg></button></header>
    <div className="personal-review-content">
      {result.error ? <div className="review-feedback" role="alert"><h3>{translatePage("Не удалось загрузить разбор")}</h3><p>{result.error}</p><button type="button" onClick={() => setAttempt(v => v + 1)}>{translatePage("Повторить")}</button></div> : !result.data ? <div className="review-feedback" role="status"><p>{translatePage("Загрузка личного прогноза…")}</p></div> : <>
        <section className="review-summary" aria-label={translatePage("Итог этапа")}><div className="review-summary-result"><h3>{result.data.event_name}</h3>
          {result.data.points == null ? <p className="review-pending">{translatePage("Ещё не рассчитан")}</p> : <p className="personal-review-score"><strong>{result.data.points}</strong><span>/ {result.data.max_points ?? '—'}<small>{translatePage("баллов")}</small></span></p>}
          {result.data.points != null && result.data.max_points != null && result.data.max_points > 0 && <div className="review-score-track" role="meter" aria-label={translatePage("Баллы за этап")} aria-valuemin={0} aria-valuemax={result.data.max_points} aria-valuenow={result.data.points}><span style={{width: `${Math.max(0, Math.min(100, result.data.points / result.data.max_points * 100))}%`}} /></div>}
        </div><div className="review-summary-action">{!participant && result.data.points != null && <ShareButton options={{kind: 'prediction', season, round}} />}</div></section>
        {!participant&&<Receipt saved={result.data.bets}/>}
        {result.data.coins&&<CoinRules rules={result.data.coins.rules} award={result.data.coins}/>}
        {items.some(item => item.status === 'unavailable') && <p className="personal-review-warning"><strong>{translatePage("Результат предварительный.")}</strong>{translatePage(" Часть фактов ещё не подтверждена. Баллы и место могут измениться после проверки.")}</p>}
        <div className="review-filters" role="group" aria-label={translatePage("Показать категории по результату")}>{filters.map(entry => <button type="button" key={entry.key} className={`review-filter filter-${entry.key}`} aria-pressed={filter === entry.key} onClick={() => setFilter(current => current === entry.key ? 'all' : entry.key)}><StatusIcon status={entry.key} /><span>{translatePage(entry.label)}</span><strong>{items.filter(item => matchesFilter(item.status, entry.key)).length}</strong></button>)}</div>
        {!result.data.complete && items.some(item => item.status === 'unknown') && <p className="personal-review-warning">{translatePage("Часть исторической разбивки не удалось восстановить по сохранённым данным. Эти баллы отмечены «—». Итог взят из сохранённого результата; подтверждать факты гонки для этой разбивки не требуется.")}</p>}
        <header className="review-list-heading"><div><h3>{translatePage("По категориям")}</h3><p aria-live="polite">{filter === 'all' ? translatePage("Все категории: {{0}}", [(items.length)]) : translatePage("Показано: {{0}} из {{1}}", [(visibleItems.length), (items.length)])}</p></div><button className="review-show-all" type="button" aria-pressed={filter === 'all'} onClick={() => setFilter('all')}>{translatePage("Все категории")}</button></header>
        <div className="personal-review-items">{visibleItems.map(item => <article key={item.key} className={`review-item review-${item.status}`}>
          <header><div className="review-item-heading"><h4>{translatePage(item.label)}</h4></div><div className="review-item-result"><span className="review-status"><StatusIcon status={item.status} />{statuses[item.status] ?? item.status}</span><span className="review-item-points"><strong>{item.points ?? '—'}</strong> / {item.maximum}<small>{translatePage("баллов")}</small></span></div></header>
          <dl className="review-comparison"><div><dt>{participant?.display_name ?? translatePage("Ваш прогноз")}</dt><dd><ReviewValue itemKey={item.key} answer={item.predicted} drivers={drivers} season={season} /></dd></div><div><dt>{translatePage("Результат гонки")}</dt><dd><ReviewValue itemKey={item.key} answer={item.actual} drivers={drivers} season={season} /></dd></div></dl>
          <details className="review-rule"><summary>{translatePage("Как считаются очки")}</summary>
            <div className="review-explanation">{item.position != null && <p className="review-position">{translatePage("Ваш пилот в классификации: ")}<strong>P{item.position}</strong></p>}<p className="review-reason">{translatePage(item.reason)}</p></div>
            <ul><li>{translatePage("Точное совпадение: ")}<strong>{item.rule.exact}{translatePage(" баллов")}</strong>.</li>
            {item.key === "first_retirement_driver" && <li>{translatePage("Если несколько пилотов сошли в одной подтверждённой первой группе, выбор любого из них считается верным. Баллы начисляются один раз.")}</li>}
            {item.rule.offsets.some(Boolean) ? <><li>{translatePage("Отклонение финишной позиции на 1 / 2 / 3 места: ")}<strong>{item.rule.offsets.join(' / ')}{translatePage(" балла")}</strong>{translatePage(". Большее отклонение: 0.")}</li><li>{translatePage("Баллы за точность и отклонение не суммируются.")}</li></> : <li>{translatePage("Нет совпадения: 0.")}</li>}
            <li>{translatePage("Если фактические данные отсутствуют, пункт не учитывается в максимуме.")}</li></ul></details>
        </article>)}</div>
        {visibleItems.length === 0 && <p className="review-empty">{items.length === 0 ? translatePage("Подробности расчёта пока не сохранены.") : translatePage("В этой группе нет категорий. Выберите другой результат или покажите все категории.")}</p>}
        {result.data.championship && Object.keys(result.data.championship).length > 0 && <section className="review-facts" aria-label={translatePage("Итоги прогноза на титул")}><h4>{translatePage("Прогноз на чемпионство")}</h4>
          {(['drivers', 'constructors'] as const).map(kind => {
            const answer = result.data?.championship?.[kind];
            if (!answer) return null;
            const actual = result.data?.race_facts?.championship;
            return <p key={kind}><strong>{answer.name || answer.id}</strong>{translatePage(" · ваш ответ: ")}{answer.yes ? translatePage("Да") : translatePage("Нет")}<br />
              {actual?.confirmed ? <>{translatePage("Результат: ")}{actual[kind] === answer.id ? translatePage("Да") : translatePage("Нет")} · {(actual[kind] === answer.id) === answer.yes ? translatePage("Угадано") : translatePage("Не угадано")}</> : translatePage("Ожидаем подтверждённые таблицы чемпионата.")}</p>;
          })}
        </section>}
        {result.data.race_facts && <details className="review-facts" aria-label={translatePage("Дополнительные данные гонки")}><summary>{translatePage("Данные гонки")}<span>{translatePage("Источники, круги и сходы")}</span></summary><div className="review-facts-content">
          <p className="review-facts-source">{translatePage("Источник: ")}{result.data.race_facts.source}</p>
          {confirmedFactsNote(result.data.race_facts.note, result.data.items) && <p>{confirmedFactsNote(result.data.race_facts.note, result.data.items)}</p>}
          {result.data.race_facts.fastest_lap && <p>{translatePage("Лучший круг: ")}{result.data.race_facts.fastest_lap.driver} · {lapTime(result.data.race_facts.fastest_lap.seconds)}{optionalNumber(result.data.race_facts.fastest_lap.lap) !== null ? translatePage(" · круг {{0}}", [(result.data.race_facts.fastest_lap.lap)]) : ''}</p>}
          {!!result.data.race_facts.laps?.length && <details><summary>{translatePage("Времена зачтённых кругов (")}{result.data.race_facts.laps.length})</summary>
            <ul>{result.data.race_facts.laps.map((lap, index) => <li key={index}>{lap.driver}{translatePage(" · круг ")}{lap.lap} · {lapTime(lap.seconds)}</li>)}</ul>
          </details>}
          <h4>{translatePage("Сходы")}</h4>
          {!!result.data.race_facts.first_retirement_drivers?.length && <p>{translatePage("Первая группа: ")}{result.data.race_facts.first_retirement_drivers.map(code => value("first_retirement_driver", code, driverNames)).join(" · ")}.
            {result.data.race_facts.retirement_order_method === "last_lap_chronology" ? translatePage(" Установлена по хронологии последних кругов.") : ""}</p>}
          {!result.data.race_facts.retirement_order_confirmed && !result.data.race_facts.first_retirement_drivers?.length && <p>{translatePage("Точная последовательность сходов не подтверждена. Порядок списка не означает порядок сходов.")}</p>}
          <ul>{result.data.race_facts.retirements?.map(row => <li key={row.driver}>{row.driver} · {resultStatus(row.status)}{optionalNumber(row.laps) !== null ? translatePage(" · завершено кругов: {{0}}", [(row.laps)]) : ""}{row.time ? ` · ${localDateTime(row.time)}` : ""}</li>)}</ul>
          <h4>{translatePage("Машина безопасности")}</h4>
          <p>{result.data.race_facts.safety_car == null ? translatePage("Нет подтверждённых данных об SC.") : result.data.race_facts.safety_car ? translatePage("SC выезжала.") : translatePage("Выездов SC не было.")}{translatePage(" VSC показана отдельно и не считается выездом SC.")}</p>
          <ul>{result.data.race_facts.safety_events?.map((event, index) => <li key={index}>{event.type} · {localDateTime(event.time)}{event.status === "7" ? translatePage(" · завершение режима") : translatePage(" · начало режима")}</li>)}</ul>
        </div></details>}
      </>}
    </div>
  </dialog>;
}
