import { TablePosition } from '../../components/TablePosition';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useLanguage } from '../../helpers/language';
import { useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { apiRequest } from '../../helpers/api';
import { optionalNumber } from '../../helpers/presentation';
import { GlassSwitch } from './GlassSwitch';
import { teamLogoUrl } from '../../helpers/f1Assets';
import { spotlightTeamMedia } from './spotlight-team-media';
import { homeTeamIdentity } from './team-identity';
import './home-standings.css';

type Standing = { position: number | null; name: string; points: number; constructorName?: string; constructorId?: string; number?: string; code?: string };
type StandingsState = { season: number; round?: number; rows: Standing[]; failed: boolean };
type Category = 'drivers' | 'teams';

function TeamMark({ id, name, season }: { id: string; name: string; season: number }) {
  const [status, setStatus] = useState<'pending' | 'ready' | 'error'>('pending');
  const src = spotlightTeamMedia(id, name, season).logo[0] || teamLogoUrl(id, name, season);
  return <>
    {status !== 'ready' && <span className="home-standing-initials">{name.replace(/\b(racing|team|f1)\b/gi, '').trim().slice(0, 3).toUpperCase()}</span>}
    {status !== 'error' && <img className="home-standing-logo" data-loaded={status === 'ready' || undefined} src={src} alt="" width="40" height="28" loading="lazy" decoding="async" onLoad={() => setStatus('ready')} onError={() => setStatus('error')} />}
  </>;
}

export function HomeStandings({ season, final }: { season: number; final: boolean }) {
  const { t: translatePage } = usePageLanguage();
  const { t, language } = useLanguage();
  const [params] = useSearchParams();
  const category: Category = params.get('standing') === 'teams' ? 'teams' : 'drivers';
  const [data, setData] = useState<Partial<Record<Category, StandingsState>>>({});
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let active = true;
    async function get(kind: Category) {
      const key = kind === 'drivers' ? 'drivers' : 'constructors';
      try {
        const result = await apiRequest<{ drivers?: Standing[]; constructors?: Standing[]; round?: number }>(`/api/${key}`, { season });
        if (active) setData(previous => ({ ...previous, [kind]: { season, round: result.round, rows: (result[key] || []).slice(0, 5), failed: false } }));
      } catch {
        if (active) setData(previous => ({ ...previous, [kind]: { season, rows: [], failed: true } }));
      }
    }
    void get('drivers');
    void get('teams');
    return () => { active = false; };
  }, [season, refresh]);

  const state = data[category]?.season === season ? data[category] : undefined;
  const drivers = category === 'drivers';
  const fullPath = `${drivers ? '/drivers' : '/constructors'}?year=${season}`;
  const leaderPoints = optionalNumber(state?.rows.find(row => Number(row.position) === 1)?.points);
  const retry = () => { setData({}); setRefresh(value => value + 1); };
  const categoryPath = (value: Category) => {
    const next = new URLSearchParams(params);
    if (value === 'drivers') next.delete('standing'); else next.set('standing', value);
    return `/${next.size ? `?${next}` : ''}`;
  };

  return <section className="home-championship" aria-labelledby="home-championship-title">
    <header className="home-championship-head">
      <div><h2 id="home-championship-title">{t(final ? 'Итоговый зачёт' : 'Чемпионат')} {season}</h2><p>{state?.rows.length ? t(state.round ? 'Пять лидеров' : 'Состав сезона') : ''}{state?.round ? (language === 'en' ? ` after round ${state.round}` : translatePage(" после этапа {{0}}", [(state.round)])) : ''}</p></div>
      <Link className="home-full-standing" to={fullPath}>{t('Полный зачёт')} <span aria-hidden="true">↗</span></Link>
    </header>
    <GlassSwitch className="home-standing-switch" label={t('Выбрать зачёт')} selected={category} items={[
      { id: 'drivers', label: t('Пилоты'), to: categoryPath('drivers') },
      { id: 'teams', label: t('Команды'), to: categoryPath('teams') },
    ]} />
    {!state ? <p className="home-empty" role="status">{t(drivers ? 'Загружаем личный зачёт…' : 'Загружаем кубок конструкторов…')}</p>
      : state.failed ? <div className="home-empty" role="status"><p>{t(drivers ? 'Не удалось загрузить очки пилотов.' : 'Не удалось загрузить очки команд.')}</p><button type="button" className="home-text-action" onClick={retry}>{t('Повторить загрузку зачёта')}</button></div>
      : !state.rows.length ? <div className="home-empty"><p>{t('Результаты сезона ещё не опубликованы.')}</p></div>
      : !state?.round ? <ul className="season-roster">{state?.rows.map(row => <li key={row.code || row.name}><Link to={fullPath}>{row.name}</Link></li>)}</ul>
      : <table className="home-standing-table">
        <caption className="home-sr-only">{language === 'en' ? `${t(drivers ? 'Личный зачёт пилотов' : 'Кубок конструкторов')}, ${season} season, top five and the points gap to the leader.` : translatePage("{{0}}, сезон {{1}}, первые пять мест. Разница в очках относительно лидера.", [(drivers ? 'Личный зачёт' : 'Кубок конструкторов'), (season)])}</caption>
        <thead><tr><th scope="col"><span className="home-sr-only">{t('Место')}</span><span aria-hidden="true">№</span></th><th scope="col">{t(drivers ? 'Пилот' : 'Команда')}</th><th scope="col">{t('Очки')}</th><th scope="col">{t('От лидера')}</th></tr></thead>
        <tbody>{state.rows.map(row => {
          const points = optionalNumber(row.points);
          const gap = points !== null && leaderPoints !== null && leaderPoints >= points ? leaderPoints - points : null;
          const team = drivers ? row.constructorName || '' : row.name;
          const number = String(row.number || '').trim();
          const hasNumber = /^\d{1,2}$/.test(number);
          return <tr className="entrant-highlight" key={`${row.position}-${row.name}`} data-team={homeTeamIdentity(row.constructorId || '', team)}>
            <td className="home-position"><TablePosition place={row.position} /></td>
            <th scope="row"><span className="home-standing-identity">
              <span className="home-standing-mark" aria-hidden="true">{drivers ? <span className="home-standing-number" data-code={!hasNumber || undefined}>{hasNumber ? number : row.code || '—'}</span> : <TeamMark key={`${season}-${row.constructorId}-${team}`} id={row.constructorId || ''} name={team} season={season} />}</span>
              <span className="home-entrant"><strong>{row.name}</strong>{drivers && row.constructorName && <small>{row.constructorName}</small>}{drivers && hasNumber && <span className="home-sr-only">{t('Номер')} {number}</span>}</span>
            </span></th>
            <td className="home-points">{points?.toLocaleString(language === 'en' ? 'en-GB' : 'ru-RU') ?? '—'}</td>
            <td className="home-gap">{gap === null ? '—' : gap === 0 ? Number(row.position) === 1 ? t('Лидер') : '0' : `−${gap.toLocaleString(language === 'en' ? 'en-GB' : 'ru-RU')}`}</td>
          </tr>;
        })}</tbody>
      </table>}
    <p className="home-standing-note">{t(drivers ? 'Личный зачёт пилотов' : 'Кубок конструкторов')} · {t('очки за сезон')}</p>
  </section>;
}
