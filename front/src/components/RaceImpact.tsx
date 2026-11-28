import { useLanguage as usePageLanguage } from '../helpers/language';
import { Link } from 'react-router-dom';
import type { useRaceRecap } from '../helpers/useRaceRecap';
import { GlossaryText } from './GlossaryText';
import { ShareButton } from './ShareButton';
import { selectRaceHighlights } from '../helpers/raceHighlights';
import '../pages/history/history.css';
type Row = {code: string; name: string; position: number; points: number; grid_position?: number | null; is_favorite_driver?: boolean; is_favorite_team?: boolean};
export function RaceImpact({season, round, rows, recap}: {season: number; round: number; rows: Row[]; recap: ReturnType<typeof useRaceRecap>}) {
  const { t: translatePage } = usePageLanguage();
  const {data, error, reload} = recap;
  const favorites = rows.filter(r => r.is_favorite_driver || r.is_favorite_team);
  const highlights = data?.highlight_candidates
    ? selectRaceHighlights(data.highlight_candidates, rows.filter(r => r.is_favorite_driver).map(r => r.code)) : data?.chronicle;
  return <section className="race-recap-panel" aria-label={translatePage("Короткий рекап гонки")}>
      <h2>{translatePage("Главное после гонки")}</h2>
      {!data && !error && <p role="status">{translatePage("Проверяем классификацию и изменения чемпионата…")}</p>}
      {error && <p role="alert">{translatePage("Рекап временно недоступен. ")}<button type="button" onClick={reload}>{translatePage("Повторить")}</button></p>}
      {data?.status === 'waiting' && <p>{translatePage(data.note)}</p>}
      {data?.status === 'partial' && <p className="history-note">{translatePage("Часть данных о чемпионате недоступна. Показаны только подтверждённые факты.")}</p>}
      {data && data.status !== 'ready' && <button type="button" onClick={reload}>{translatePage("Проверить обновление")}</button>}
      {!!data?.items.length && <div className="race-recap-list">{data.items.map(item => <article key={item.category}><h3>{translatePage(item.title)}</h3><p><GlossaryText>{translatePage(item.text)}</GlossaryText></p></article>)}</div>}
      {!!data?.items.length && <p className="history-note">{translatePage("Изменения чемпионата — за весь уик-энд. Первые победы и подиумы — в этом сезоне.")}</p>}
      {!!data?.items.length && <ShareButton options={{kind: 'recap', season, round}}>{translatePage("Отправить главное о гонке")}</ShareButton>}
      {!!highlights?.length && <details className="race-news" aria-label={translatePage("Интересные моменты гонки")}>
        <summary>{translatePage("Интересные моменты гонки")}</summary>
        <ul>{highlights.map(item => <li key={item.url}><GlossaryText>{translatePage(item.title)}</GlossaryText></li>)}</ul>
      </details>}
      {!!data?.commentary?.entries?.length && <details className="race-news" aria-label={translatePage("Текстовая хроника гонки")}>
        <summary>{translatePage("Текстовая хроника гонки")}</summary>
        <ol>{data.commentary.entries.map(item => <li key={item.url}><GlossaryText>{translatePage(item.title)}</GlossaryText></li>)}</ol>
      </details>}
      {!!data?.news?.length && <details className="race-news" aria-label={translatePage("Новости после гонки")}>
        <summary>{translatePage("Новости после гонки")}</summary>
        <ul>{data.news.slice(0, 3).map(item => <li key={item.url}>
          <a href={item.url} target="_blank" rel="noopener noreferrer">{translatePage(item.title)} ↗</a>
          <small>{item.publisher} · {new Date(item.published_at).toLocaleDateString('ru-RU')}</small>
        </li>)}</ul>
      </details>}
      {favorites.length > 0 && <details><summary>{translatePage("Ваше избранное · ")}{favorites.length}</summary><ul>{favorites.map(row => <li key={row.code}>{row.name} — P{row.position}, {row.points ?? '—'}{translatePage(" очк.")}</li>)}</ul></details>}
      <p><Link className="ui-action-link" to={`/predictions?tab=history&reviewSeason=${season}&reviewRound=${round}`}>{translatePage("Как это повлияло на мой прогноз →")}</Link></p>
  </section>;
}
