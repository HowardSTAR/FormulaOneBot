import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { apiRequest } from '../../helpers/api';
import { PersonalReview } from './PersonalReview';
import './season-progress.css';
import { ShareButton } from '../../components/ShareButton';

type Round = {coins?: number;season: number; round: number; event_name: string; points: number; max_points: number};
type Progress = {season: number; history: Round[]; best_points: number | null; average_points: number | null;
  place: number | null; place_change: number | null; gap_to_higher: number | null; previous_points: number | null; achievements: string[];
  categories: {label: string; exact: number; known: number}[];
  latest: (Round & {items: {label: string; status: string}[]}) | null};

export function SeasonProgress() {
  const { t: translatePage } = usePageLanguage();
  const [data, setData] = useState<Progress | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);
  const [review, setReview] = useState<{season: number; round: number} | null>(() => {
    const query = new URLSearchParams(window.location.search);
    const season = Number(query.get('reviewSeason'));
    const round = Number(query.get('reviewRound'));
    return Number.isInteger(season) && season >= 1950 && season <= 2100 && Number.isInteger(round) && round >= 1 && round <= 40
      ? {season, round} : null;
  });
  useEffect(() => {
    let active = true;
    apiRequest<Progress>('/api/predictions/personal-season').then(value => {if (active) {setData(value); setError('');}})
      .catch(e => {if (active) setError(String(e.message));});
    return () => {active = false;};
  }, [retry]);
  return <section className="season-progress" aria-label={translatePage("Моя история прогнозов")}>
    <header className="season-progress-heading"><div><h3>{translatePage("Мой сезон ")}{data?.season}</h3></div>{data && <span className="season-progress-count">{translatePage("Рассчитано этапов: ")}{data.history.length}</span>}</header>
    {error && <div className="season-progress-error" role="alert"><p>{translatePage(error)}</p><button onClick={() => setRetry(v => v + 1)}>{translatePage("Повторить")}</button></div>}
    {!data && !error && <p role="status">{translatePage("Загружаем историю…")}</p>}
    {data && <>
      <div className="season-progress-overview">
      {data.latest ? <article className="season-progress-latest">
        <header><div><h4>{data.latest.event_name}</h4><p className="season-progress-round-label">{translatePage("Этап ")}{data.latest.round}{translatePage(" · последний результат")}</p></div><p className="season-progress-score"><strong>{data.latest.points}</strong><span>/ {data.latest.max_points}{translatePage(" баллов")}</span></p></header>
        <p>{data.latest.items.some(i => i.status === 'exact') ? translatePage("Точно угадано: {{0}}.", [(data.latest.items.filter(i => i.status === 'exact').map(i => i.label).join(' · '))]) : translatePage("Посмотрите, как начислены баллы по каждой категории.")}</p>
        {data.latest.items.some(i => i.status === 'unavailable') && <p>{translatePage("Часть результатов ещё ожидается. Отсутствие данных не считается ошибкой прогноза.")}</p>}
        {data.latest.items.some(i => i.status === 'unknown') && <p>{translatePage("Часть исторической разбивки не сохранена. Итоговые баллы доступны в таблице.")}</p>}
        {data.previous_points !== null && <p className="season-progress-note">{translatePage("Предыдущий этап: ")}{data.previous_points}{translatePage(" баллов. Максимум зависит от спринта и подтверждённых данных.")}</p>}
        <div className="season-progress-actions"><button className="season-progress-primary" onClick={() => setReview(data.latest)}>{translatePage("Разобрать последний этап ")}<span aria-hidden="true">→</span></button><ShareButton options={{kind: 'prediction', season: data.latest.season, round: data.latest.round}} /></div>
      </article> : <p>{translatePage("После расчёта вашего первого этапа здесь появятся результаты.")}</p>}
      <div className="season-progress-summary"><dl className="season-progress-metrics"><div><dt>{translatePage("Лучший этап")}</dt><dd>{data.best_points ?? '—'}<small>{translatePage("баллов")}</small></dd></div><div><dt>{translatePage("Среднее за этап")}</dt><dd>{data.average_points ?? '—'}<small>{translatePage("баллов")}</small></dd></div><div><dt>{translatePage("Место в сезоне")}</dt><dd>{data.place ?? '—'}<small>{translatePage("в общем зачёте")}</small></dd></div></dl>
      {(data.place_change !== null || data.gap_to_higher !== null) && <div className="season-progress-standing">
        {data.place_change !== null && <p>{data.place_change === 0 ? translatePage("Место не изменилось после последнего этапа.") : translatePage("Изменение места после последнего этапа: {{0}}{{1}}.", [(data.place_change > 0 ? '+' : ''), (data.place_change)])}</p>}
        {data.gap_to_higher !== null && <p>{translatePage("До участника выше в зачёте: ")}<strong>{data.gap_to_higher}{translatePage(" баллов")}</strong>.</p>}
        <small>{translatePage("По текущему пересчитанному зачёту.")}</small>
      </div>}
      </div></div>
      <details className="season-progress-accuracy"><summary>{translatePage("Точность по категориям")}</summary>
        <p>{translatePage("Только точные попадания среди подтверждённых результатов; неизвестные исходы исключены.")}</p>
        <dl>{data.categories.map(c => <div key={c.label}><dt>{translatePage(c.label)}</dt><dd>{c.known > 0 ? translatePage("{{0}} из {{1}} · {{2}}%", [(c.exact), (c.known), (Math.round(c.exact / c.known * 100))]) : translatePage("Ещё нет результатов")}</dd></div>)}</dl>
      </details>
      {data.achievements.length > 0 && <div className="season-progress-achievements"><h4>{translatePage("Достижения")}</h4><ul>{data.achievements.map(achievement => <li key={achievement}><span aria-hidden="true">✦</span>{achievement}</li>)}</ul></div>}
      <section className="season-progress-history" aria-labelledby="season-rounds-title"><header><h4 id="season-rounds-title">{translatePage("Мои этапы")}</h4><span>{translatePage("Нажмите на этап для разбора")}</span></header>
        <div className="season-progress-rounds">{[...data.history].reverse().map(r => <button key={`${r.season}:${r.round}`} onClick={() => setReview(r)}><span><small>{translatePage("Этап ")}{r.round}{r.coins!=null&&` · +${r.coins} TT`}</small><span>{r.event_name || translatePage("Этап {{0}}", [(r.round)])}</span></span><strong>{r.points}<small> / {r.max_points}</small><span aria-hidden="true">↗</span></strong></button>)}</div>
        {data.history.length === 0 && <p>{translatePage("Рассчитанные этапы появятся здесь после гонки.")}</p>}
      </section>
      <Link className="ui-action-link season-progress-next" to="/next-race">{translatePage("Следующий уик-энд →")}</Link>
    </>}
    {review && <PersonalReview season={review.season} round={review.round} onClose={() => setReview(null)} />}
  </section>;
}
