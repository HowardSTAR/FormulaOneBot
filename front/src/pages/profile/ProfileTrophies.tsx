import { useLanguage as usePageLanguage } from '../../helpers/language';
import { Fragment, useEffect, useState } from 'react';
import { apiRequest } from '../../helpers/api';
import { TROPHY_BADGE_CHANGED, TROPHY_UPDATED, trophyImage, type TrophyAward, type TrophyCollection, type TrophyFamily, type TrophyLevel } from '../../helpers/trophies';
import './trophies.css';

function Medal({ family, level }: { family: string; level: number }) {
  return <img src={trophyImage(family, level)} alt="" width="256" height="256" loading="lazy" />;
}

export default function ProfileTrophies({ userId, owner, onBadge }: { userId: number; owner: boolean; onBadge: (badge: TrophyAward | null) => void }) {
  const { t: translatePage, locale: interfaceLocale } = usePageLanguage();
  const [data, setData] = useState<TrophyCollection | null>(null);
  const [error, setError] = useState(''), [notice, setNotice] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [active, setActive] = useState('oracle'), [levels, setLevels] = useState<Record<string,number>>({});
  const [mode, setMode] = useState<'collection' | 'badge'>('collection');
  const [draft, setDraft] = useState<string | null>(null), [busy, setBusy] = useState(false);
  useEffect(() => {
    let valid = true;
    const apply = (value: TrophyCollection) => {
      if (!valid || !Array.isArray(value.families) || value.user_id !== userId) return;
      setData(value); onBadge(value.badge);
      setDraft(value.badge?.id || null);
    };
    const update = (event: Event) => { if (owner) apply((event as CustomEvent<TrophyCollection>).detail); };
    void apiRequest<TrophyCollection>(`/api/profiles/${owner ? 'me' : userId}/trophies`).then(apply)
      .catch(() => { if (valid) setError('Не удалось загрузить трофеи. Попробуйте ещё раз.'); });
    window.addEventListener(TROPHY_UPDATED, update);
    return () => { valid = false; window.removeEventListener(TROPHY_UPDATED, update); };
  }, [userId, owner, onBadge, attempt]);
  const families = data?.families || [];
  const selected = families.find(family => family.id === active) || families[0];
  function levelFor(family: TrophyFamily) {
    return family.levels.find(level => level.level === levels[family.id])
      || [...family.levels].reverse().find(level => level.earned_at) || family.levels[0];
  }
  function select(family: TrophyFamily, level: TrophyLevel) {
    setActive(family.id); setLevels(previous => ({ ...previous, [family.id]: level.level }));
  }
  async function saveBadge() {
    if (!data) return;
    setBusy(true); setNotice('');
    try {
      await apiRequest('/api/profiles/me/trophy-badge', { id: draft }, 'PATCH');
      const badge = data.earned.find(award => award.id === draft) || null;
      setData({ ...data, badge }); onBadge(badge);
      window.dispatchEvent(new CustomEvent(TROPHY_BADGE_CHANGED, { detail: { userId, badge } }));
      setNotice(badge ? 'Бейдж профиля сохранён' : 'Бейдж убран');
    } catch (e) { setNotice(e instanceof Error ? e.message : 'Не удалось сохранить бейдж'); }
    finally { setBusy(false); }
  }
  function details(family: TrophyFamily, mobile = false) {
    const level = levelFor(family);
    const earned = Boolean(level.earned_at);
    const progress = level.progress || 0;
    return <section id={`trophy-details-${mobile ? 'mobile' : 'desktop'}`} className={`trophy-details trophy-details-${mobile ? 'mobile' : 'desktop'}`} aria-label={translatePage("Условия: {{0}}", [(family.name)])}>
      <div className="trophy-detail-heading"><Medal family={family.id} level={level.level} /><div aria-live="polite" aria-atomic="true"><span>{family.group} · {level.earned_at ? translatePage("✓ Получен") : translatePage("Не открыт")}</span><h3>{family.name}</h3></div></div>
      <div className="trophy-tier-controls" role="group" aria-label={translatePage("Уровни: {{0}}", [(family.name)])}>{family.levels.map(item => <button key={item.level} type="button" aria-pressed={item.level === level.level} onClick={() => select(family,item)}>{item.tier}</button>)}</div>
      <p className="trophy-level-label">{level.tier} · {level.level + 1} / 3{level.season > 0 && ` · ${level.season}`}</p>
      {owner ? <><p className="trophy-condition">{level.condition}</p>
        <div className="trophy-progress" role="progressbar" aria-label={`${family.name}, ${level.tier}`} aria-valuemin={0} aria-valuemax={level.target || 1} aria-valuenow={Math.min(progress,level.target || 1)}>
          <i style={{ width: `${earned ? 100 : level.target ? Math.min(100,progress / level.target * 100) : 0}%` }} /></div>
        <div className="trophy-progress-copy"><span>{earned ? translatePage("✓ Условие выполнено") : `${progress} / ${level.target ?? '—'}`}</span><span>{earned ? translatePage("Получен") : family.id === 'rhythm' && level.level === 2 && level.target && progress >= level.target && !data?.season_closed ? translatePage("Ждём конца сезона") : translatePage("В процессе")}</span></div>
        <details><summary>{translatePage("ⓘ Что засчитывается")}</summary><p>{level.rule}</p></details>
        <button className="trophy-equip" type="button" disabled={!earned} onClick={() => { setDraft(level.id); setMode('badge'); }}>{data?.badge?.id === level.id ? translatePage("✓ Бейдж профиля") : earned ? translatePage("Сделать бейджем") : translatePage("Сначала откройте трофей")}</button></>
        : <p className="trophy-earned-date">{translatePage("Получен ")}{new Date(`${level.earned_at?.replace(' ','T')}Z`).toLocaleDateString(interfaceLocale)}{level.season > 0 && translatePage(" · сезон {{0}}", [(level.season)])}</p>}
    </section>;
  }
  const selectedRow = Math.floor(families.indexOf(selected) / 3);
  return <section className="profile-trophies profile-panel" id="profile-trophies" aria-labelledby="profile-trophies-title">
    <div className="profile-section-backdrop profile-trophies-backdrop" aria-hidden="true">
      <img src={trophyImage('rhythm', 1)} alt="" width="256" height="256" loading="lazy" />
      <img src={trophyImage('oracle', 2)} alt="" width="256" height="256" loading="lazy" />
      <img src={trophyImage('podium', 0)} alt="" width="256" height="256" loading="lazy" />
    </div>
    <header className="trophy-heading"><div><h2 id="profile-trophies-title">{translatePage("Трофеи")}</h2><span>{owner ? translatePage("{{0}} получено · {{1}} категорий", [(data?.earned.length ?? '—'), (data?.families.length ?? '—')]) : translatePage("{{0}} получено", [(data?.earned.length ?? '—')])}</span></div>
      {owner && <nav aria-label={translatePage("Коллекция и бейдж")}><button type="button" aria-pressed={mode === 'collection'} onClick={() => setMode('collection')}>{translatePage("Коллекция")}</button><button type="button" aria-pressed={mode === 'badge'} onClick={() => { setDraft(data?.badge?.id || null); setMode('badge'); }}>{translatePage("Бейдж профиля")}</button></nav>}</header>
    {error && <div><p role="alert">{translatePage(error)}</p><button type="button" className="profile-panel-action" onClick={() => { setError(''); setAttempt(value => value + 1); }}>{translatePage("Повторить загрузку")}</button></div>}
    {!data && !error && <p role="status">{translatePage("Загружаем трофеи…")}</p>}
    {data && mode === 'collection' && <>
      <p className="trophy-hint">{translatePage("Выберите трофей, чтобы ")}{owner ? translatePage("посмотреть условия и сменить уровень") : translatePage("посмотреть полученные уровни")}.</p>
      {owner && !data.calendar_known && <p className="profile-muted">{translatePage("Календарь сезона уточняется. Цели за половину и весь сезон появятся после обновления расписания.")}</p>}
      <div className="trophy-collection"><div className="trophy-grid">{families.map((family,index) => {
        const level = levelFor(family);
        return <Fragment key={family.id}><article className={`trophy-card${family.id === selected?.id ? ' is-active' : ''}`} data-family={family.id}>
          <button type="button" className="trophy-art" aria-label={translatePage("{{0}}, {{1}}, {{2}}: показать условие", [(family.name), (level.tier), (level.earned_at ? 'получен' : 'не открыт')])} aria-pressed={family.id === selected?.id} aria-controls="trophy-details-desktop trophy-details-mobile" onClick={() => setActive(family.id)}
            onTouchStart={event => { event.currentTarget.dataset.touchX=String(event.touches[0].clientX); event.currentTarget.dataset.touchY=String(event.touches[0].clientY); }}
            onTouchEnd={event => { const x=Number(event.currentTarget.dataset.touchX),y=Number(event.currentTarget.dataset.touchY),dx=event.changedTouches[0].clientX-x,dy=event.changedTouches[0].clientY-y; if(Math.abs(dx)>25 && Math.abs(dx)>Math.abs(dy)*1.3){const i=family.levels.indexOf(level); select(family,family.levels[Math.max(0,Math.min(family.levels.length-1,i+(dx<0?1:-1)))]);} }}>
            <Medal family={family.id} level={level.level} />
            <span className="trophy-card-title">{family.name}</span>
            <span className="trophy-card-tier">{level.tier}</span>
            <span className="trophy-card-status">{level.earned_at ? translatePage("✓ Получен") : translatePage("Не открыт")}</span>
            {owner && <span className="trophy-card-progress" aria-hidden="true"><i style={{ width: `${level.earned_at ? 100 : level.target ? Math.min(100,(level.progress || 0) / level.target * 100) : 0}%` }} /></span>}
          </button>
        </article>{selected && (index === families.length-1 || index % 3 === 2) && Math.floor(index/3) === selectedRow && details(selected,true)}</Fragment>;
      })}</div>{selected && details(selected)}</div>
      {!data.earned.length && !owner && <p className="profile-muted">{translatePage("Первые трофеи ещё впереди.")}</p>}
      {data.earned.some(award => award.season > 0 && award.season !== data.season) && <div className="trophy-season-archive"><h3>{translatePage("Предыдущие сезоны")}</h3><div>{data.earned.filter(award => award.season > 0 && award.season !== data.season).map(award => <span key={award.id}><Medal family={award.family} level={award.level} />{award.tier} · {award.season}</span>)}</div></div>}
      {owner && <p className="trophy-hint">{translatePage("Полученные награды сохраняются навсегда. Поддержка — отдельная необязательная ветка.")}</p>}
    </>}
    {data && mode === 'badge' && <div className="trophy-badge-editor"><p>{translatePage("Один знак рядом с именем. Можно выбрать любой полученный уровень.")}</p>
      <div className="trophy-badge-picks">{data.earned.map(award => <button key={award.id} type="button" aria-pressed={draft === award.id} disabled={busy} onClick={() => setDraft(award.id)}><Medal family={award.family} level={award.level} /><span>{award.name}<small>{award.tier}{award.season > 0 && ` · ${award.season}`}</small></span></button>)}</div>
      <button type="button" className="trophy-none" aria-pressed={draft === null} disabled={busy} onClick={() => setDraft(null)}>{translatePage("Без бейджа")}</button>
      <button type="button" className="profile-primary" disabled={busy || draft === (data.badge?.id || null)} onClick={() => void saveBadge()}>{busy ? translatePage("Сохраняем…") : translatePage("Сохранить бейдж")}</button>
    </div>}
    {notice && <p role="status">{translatePage(notice)}</p>}
  </section>;
}
