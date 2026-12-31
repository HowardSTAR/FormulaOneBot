import { TablePosition } from '../../components/TablePosition';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { SelectField } from '../../components/CustomSelect';
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../helpers/api';
import './season-progress.css';
import { CoinRules } from '../../components/CoinRules';
import type { Policy } from '../../components/coins';
import { ShareButton } from '../../components/ShareButton';

type League = {id: number; name: string; owner: boolean; invite_token: string | null; mode: 'season' | 'cup'; season: number | null; rounds: {round: number; event_name: string}[]};
export type ScoreEntry = {user_id: number; display_name: string; total_points: number; place_change?: number | null; history: {round: number; points: number; coins?: number; bonus?: number}[]};
export function StageScores({entries, round, rewards}: {entries: ScoreEntry[]; round: number; rewards?: Policy}) {
  const { t: translatePage } = usePageLanguage();
  const sorted = entries.flatMap(e => {
    const r = e.history.find(h => h.round === round);
    return r ? [{...e, ...r}] : [];
  }).sort((a,b) => b.points - a.points || a.display_name.localeCompare(b.display_name));
  const first = sorted.find(e => e.bonus);
  const places = new Map<number, number>();
  sorted.forEach((entry, index) => {
    if (!places.has(entry.points)) places.set(entry.points, index + 1);
  });
  return <>
    {rewards && <>
      <p>{first ? translatePage('Быстрый старт') + ' · ' + first.display_name + ' +' + first.bonus + ' TT' : translatePage('Бонус не начислен')}</p>
      <CoinRules rules={rewards} />
    </>}
    <ol className="league-score-list">
      {sorted.map(e => <li key={e.user_id}>
        <TablePosition place={places.get(e.points)} standalone /> {e.display_name}
        {rewards && e.coins != null && <small>+{e.coins} TT</small>}
        <b>{e.points}{translatePage(" очк.")}</b>
      </li>)}
      {!sorted.length && <li>{translatePage("Результатов этого этапа пока нет.")}</li>}
    </ol>
  </>;
}

export function LeaguePanel() {
  const { t: translatePage } = usePageLanguage();
  const [params, setParams] = useSearchParams();
  const leagueId = Number(params.get('league'));
  const selected = Number.isSafeInteger(leagueId) && leagueId > 0 ? leagueId : null;
  const year = Number(params.get('season'));
  const season = Number.isInteger(year) && year >= 1950 && year <= 2100 ? year : undefined;
  const scoreKey = `${selected}:${season}`;
  const selectLeague = (id: number | null) => setParams(previous => {
    const next = new URLSearchParams(previous);
    if (id) next.set('league', String(id)); else next.delete('league');
    return next;
  });
  const [leagues, setLeagues] = useState<League[]>([]);
  const [loadedKey, setLoadedKey] = useState('');
  const [scores, setScores] = useState<{entries: ScoreEntry[]; rounds: {round: number; event_name: string}[]; season: number; mode: string; cup_rounds?: {round: number; event_name: string}[]} | null>(null);
  const [round, setRound] = useState(0);
  const [name, setName] = useState('');
  const [mode, setMode] = useState<'season' | 'cup'>('season');
  const [success, setSuccess] = useState('');
  const [token, setToken] = useState(() => new URLSearchParams(window.location.hash.slice(1)).get('invite') || '');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let active = true;
    apiRequest<{leagues: League[]}>('/api/predictions/leagues').then(d => {if (active) setLeagues(d.leagues);}).catch(e => {if (active) setError(e.message);});
    return () => {active = false;};
  }, [version]);
  useEffect(() => {
    if (!selected) return;
    let active = true;
    apiRequest<NonNullable<typeof scores>>(`/api/predictions/leagues/${selected}`, {season}).then(d => {
      if (active) { setScores(d); setLoadedKey(scoreKey); }
    }).catch(e => {if (active) setError(e.message);});
    return () => {active = false;};
  }, [selected, season, scoreKey, version]);
  useEffect(() => {
    if (scores && loadedKey === scoreKey) document.getElementById(`prediction-league-${selected}`)?.scrollIntoView({block: 'start'});
  }, [scores, loadedKey, scoreKey, selected]);
  const action = async (path: string, body: Record<string, string>) => {
    setBusy(true); setError('');
    try {const result = await apiRequest<{id?: number}>(path, body, 'POST'); setVersion(v => v + 1); setScores(null); selectLeague(result.id || null); setSuccess(path.endsWith('/join') ? 'Вы вступили в лигу.' : path.endsWith('/leagues') ? 'Лига создана. Пригласите друзей кнопкой ниже.' : 'Изменения сохранены.');}
    catch (e) {setError(e instanceof Error ? e.message : 'Не удалось выполнить действие');}
    finally {setBusy(false);}
  };
  return <section className="season-progress">
    <h3>{translatePage("Приватные лиги")}</h3>
    <p>{translatePage("Сравнивайте очки с друзьями. Ответы прогнозов остаются личными. В сезонной лиге учитываются все этапы сезона; в мини-чемпионате — только три выбранных будущих этапа.")}</p>
    {success && <p role="status">{success}</p>}
    {error && <p role="alert">{translatePage(error)} <button onClick={() => {setError(''); setVersion(v => v + 1);}}>{translatePage("Повторить загрузку")}</button></p>}
    <form onSubmit={e => {e.preventDefault(); void action('/api/predictions/leagues', {name, mode});}}>
      <label>{translatePage("Название лиги ")}<input required minLength={2} maxLength={50} value={name} onChange={e => setName(e.target.value)} /></label>
      <label>{translatePage("Формат ")}<SelectField value={mode} onChange={e => setMode(e as 'season' | 'cup')}><option value="season">{translatePage("Весь сезон")}</option><option value="cup">{translatePage("Следующие три этапа · новый старт")}</option></SelectField></label>
      <button disabled={busy}>{busy ? translatePage("Сохраняем…") : translatePage("Создать лигу")}</button>
    </form>
    <details open={Boolean(token)}><summary>{translatePage("Вступить по приглашению")}</summary><p>{translatePage("Вступление откроет участникам ваше имя и очки, но не ответы.")}</p>
      <form onSubmit={e => {e.preventDefault(); void action('/api/predictions/leagues/join', {token});}}>
        <label>{translatePage("Код приглашения ")}<input required minLength={40} maxLength={64} value={token} onChange={e => setToken(e.target.value.trim())} /></label>
        <button disabled={busy}>{translatePage("Вступить")}</button>
      </form>
    </details>
    {leagues.map(l => <article key={l.id} id={`prediction-league-${l.id}`}>
      <button onClick={() => {setScores(null); setRound(0); selectLeague(l.id); setVersion(v => v + 1);}}>{l.name} · {l.mode === 'cup' ? translatePage("3 этапа") : translatePage("Сезон")} →</button>
      {l.mode === 'cup' && <p>{l.season}: {l.rounds.map(r => r.event_name).join(' · ')}</p>}
      {l.owner && <ShareButton options={{kind: 'league', league_id: l.id}}>{translatePage("Пригласить друзей")}</ShareButton>}
      {l.owner ? <details><summary>{translatePage("Управление приглашением (30 дней)")}</summary>
        <input aria-label={translatePage("Ссылка приглашения")} readOnly value={`${window.location.origin}/predictions?tab=leagues#invite=${l.invite_token}`} onFocus={e => e.target.select()} />
        <button disabled={busy} onClick={() => void action(`/api/predictions/leagues/${l.id}`, {action: 'rotate'})}>{translatePage("Заменить ссылку и отозвать старую")}</button>
      </details> : <button disabled={busy} onClick={() => void action(`/api/predictions/leagues/${l.id}`, {action: 'leave'})}>{translatePage("Покинуть лигу")}</button>}
      {selected === l.id && (scores && loadedKey === scoreKey ? <>
        <label>{translatePage("Зачёт ")}<SelectField value={round} onChange={e => setRound(Number(e))}><option value={0}>{scores.mode === 'cup' ? translatePage("Мини-чемпионат · 3 этапа") : translatePage("Сезон {{0}}", [(scores.season)])}</option>{scores.rounds.map(r => <option key={r.round} value={r.round}>{r.event_name}</option>)}</SelectField></label>
        {round ? <StageScores entries={scores.entries} round={round} /> : <ol className="league-score-list">{scores.entries.map((e, index) => <li key={e.user_id}><TablePosition place={index + 1} standalone /> {e.display_name} {e.place_change != null && <small>{e.place_change > 0 ? '↑' : e.place_change < 0 ? '↓' : '·'}{Math.abs(e.place_change)}</small>}<b>{e.total_points}{translatePage(" очк.")}</b></li>)}</ol>}
      </> : <p role="status">{translatePage("Загружаем таблицу…")}</p>)}
    </article>)}
    {!leagues.length && <p>{translatePage("Пока нет лиг. Создайте свою или примите приглашение друга.")}</p>}
  </section>;
}
