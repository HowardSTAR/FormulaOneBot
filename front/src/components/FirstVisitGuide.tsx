import { lazy, Suspense, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { trackHomeEvent } from '../helpers/analytics';
import { apiRequest } from '../helpers/api';
import { useAuthState } from '../helpers/auth';
import { useLanguage } from '../helpers/language';
import {
  interests, notificationChannels, notificationTopics, ONBOARDING_CHANGED, ONBOARDING_START,
  readOnboarding, saveOnboarding, type Channel, type CompanionPreferences, type Interest,
} from '../helpers/onboarding';
import './first-visit-guide.css';
import {homeTeamIdentity} from '../pages/index/team-identity'
import '../pages/index/home-team-colors.css'
import {useFan,seedFan,saveFan,type Fan} from '../helpers/fan';
const FanChoices=lazy(()=>import('./FanChoices'));

const sessions = [
  { bit: 4, label: 'Гонка' }, { bit: 1, label: 'Практики FP1–FP3' },
  { bit: 2, label: 'Квалификация' }, { bit: 8, label: 'Спринт-квалификация' },
  { bit: 16, label: 'Спринт' },
];

export function FirstVisitGuide() {
  const { t } = useLanguage();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const auth = useAuthState();
  const body = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const seeded = useRef(false);
  const isHome = pathname === '/';
  const [open, setOpen] = useState(false);
  const [step, setStep] = useState(1);
  const [pref, setPref] = useState<CompanionPreferences | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [interest, setInterest] = useState<Interest>(() => readOnboarding()?.interest ?? 'weekend');
  const [channel, setChannel] = useState<Channel>('inbox');
  const [sessionMask, setSessionMask] = useState(0);
  const [topics, setTopics] = useState(0);
  const [sound, setSound] = useState(false);
  const accountMode = auth.signedIn && pref !== null;
  const [attempt, setAttempt] = useState(0);

  const fan=useFan(auth.loaded && auth.signedIn)
  useLayoutEffect(()=>{
    const root=document.documentElement
    if(!fan?.team_colors||!fan.team)return
    const id=homeTeamIdentity('',fan.team)
    if(id==='unknown')return
    root.dataset.team=id
    return ()=>{delete root.dataset.team}
  },[fan])
  useLayoutEffect(()=>{
    const root=document.documentElement;
    const color=fan?.personal?.theme;
    if(!color || !/^#[a-f0-9]{6}$/i.test(color)) return;
    root.style.setProperty('--tt-paint',color);
    root.dataset.paint='equipped';
    return ()=>{root.style.removeProperty('--tt-paint');delete root.dataset.paint};
  },[fan?.personal?.theme]);
  const [draft,setDraft]=useState<Fan>()
  const total=draft?4:2
  const draftId=draft?.id
  const draftKey=draftId?'guide-preferences-'+draftId:''
  const started=useRef<number|undefined>(undefined)
  useEffect(()=>{
    if(!fan){started.current=undefined;setDraft(undefined);return}
    if(!fan.first||started.current===fan.id||!['/','/profile'].includes(pathname))return
    started.current=fan.id
    setStep(fan.step)
    setDraft(seedFan(fan))
    setOpen(true)
  },[fan,pathname])
  useEffect(()=>{
    if(!draft||!open||!draft.first)return
    const timeout=setTimeout(()=>{try{sessionStorage.setItem('fan-'+draft.id,JSON.stringify(draft))}catch{/* optional */}},150)
    return ()=>clearTimeout(timeout)
  },[draft,open])
  useEffect(()=>{
    if(!draftKey||!open||!pref||!draft?.first||loading)return
    try{sessionStorage.setItem(draftKey,JSON.stringify({interest,channel,sessions:sessionMask,topics,sound}))}catch{/* optional */}
  },[draftKey,open,pref,draft?.first,loading,interest,channel,sessionMask,topics,sound])
  async function advance(target:number,skip=false){
    if(saving)return
    if(!draft){setStep(target);return}
    setSaving(true);setError('')
    try{
      const data=await saveFan({step:target,...skip?{}:step===2?{name:draft.name,nickname:draft.nickname,avatar:draft.avatar}:step===3?{season:draft.season,drivers:draft.drivers,team:draft.team||'',experience:draft.experience||'',team_colors:draft.team_colors}:{}})
      if(skip&&step===2&&target>step)setDraft({...draft,name:data.name,nickname:data.nickname,avatar:data.avatar})
      setStep(target)
    }catch{setError('Не удалось сохранить настройки. Попробуйте ещё раз.')}finally{setSaving(false)}
  }
  const replay = useEffectEvent(() => {
    trigger.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    setDraft(fan?seedFan(fan):undefined);setStep(1);
    setError('');
    setOpen(true);
    setAttempt(value => value + 1);
    if (!isHome) navigate('/');
  });
  useEffect(() => {
    const start = () => replay();
    window.addEventListener(ONBOARDING_START, start);
    return () => window.removeEventListener(ONBOARDING_START, start);
  }, []);

  useEffect(() => {
    if (!auth.loaded || !auth.signedIn || !open) return;
    let active = true;
    setLoading(true);
    void apiRequest<CompanionPreferences>('/api/account/companion').then(current => {
      if (!active) return;
      setPref(current);
      seeded.current = false;
      setInterest(current.companion_interest && current.companion_interest !== 'skipped' ? current.companion_interest : readOnboarding()?.interest ?? 'weekend');
      const firstRun = !current.companion_interest && !current.reminder_sessions && !current.notification_topics && current.notification_channel === 'inbox';
      const defaultChannel = current.telegram_linked ? 'telegram' : 'inbox';
      setChannel(firstRun ? defaultChannel : current.notification_channel ?? defaultChannel);
      setSessionMask(current.reminder_sessions);
      setTopics(current.notification_topics);
      setSound(Boolean(current.notifications_enabled));
      if(draftKey){
        try{
          const saved=JSON.parse(sessionStorage.getItem(draftKey)||'null')
          if(saved){setInterest(saved.interest);setChannel(saved.channel);setSessionMask(saved.sessions);setTopics(saved.topics);setSound(saved.sound)}
        }catch{/* fall back to server settings */}
      }
    }).catch(() => {
      if (active) setError('Не удалось загрузить настройки. Попробуйте ещё раз.');
    }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [auth.loaded, auth.signedIn, open, attempt,draftKey]);

  useEffect(() => {
    if (!open) return;
    trackHomeEvent('guide_opened');
    return () => trackHomeEvent('guide_closed');
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    const root = document.documentElement;
    root.dataset.onboardingActive = 'true';
    window.dispatchEvent(new Event(ONBOARDING_CHANGED));
    return () => {
      delete root.dataset.onboardingActive;
      window.dispatchEvent(new Event(ONBOARDING_CHANGED));
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    body.current?.scrollTo(0, 0);
    title.current?.focus({ preventScroll: true });
  }, [open, step]);

  useEffect(() => {
    if (!open || !isHome) return;
    if (step === total) {
      if (window.matchMedia('(min-width: 900px)').matches) {
        document.querySelector('.app-content')?.scrollTo({ top: 0, behavior: 'instant' });
      }
      return;
    }
    // The frame stays attached to the schedule during native scrolling.
    const page = document.querySelector('.route-home');
    if (!page) return;
    const reveal = () => {
      const target = page.querySelector('.home-schedule > summary');
      if (!target) return false;
      target.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
      return true;
    };
    if (reveal()) return;
    const observer = new MutationObserver(() => { if (reveal()) observer.disconnect(); });
    observer.observe(page, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [open, isHome, step,total]);

  const dismiss = useEffectEvent(() => { void finish(true); });
  useEffect(() => {
    if (!open) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented && !document.querySelector('dialog[open]')) dismiss();
    };
    window.addEventListener('keydown', escape);
    return () => window.removeEventListener('keydown', escape);
  }, [open]);

  async function finish(skip: boolean) {
    if (saving) return;
    if (accountMode || draft) {
      setSaving(true);
      setError('');
      try {
        if (pref && (!skip || !pref.companion_interest)) {
          await apiRequest('/api/account/companion', skip ? { interest: 'skipped' } :
            { interest, channel, topics, sessions: sessionMask, sound }, 'POST');
        }
        if(draft){
          await saveFan({finish:skip?'skipped':'completed'})
          try{sessionStorage.removeItem('fan-'+draft.id);sessionStorage.removeItem(draftKey)}catch{/* optional */}
        }
      } catch {
        if (!skip || draft) {
          setError('Не удалось сохранить настройки. Попробуйте ещё раз.');
          return;
        }
      } finally {
        setSaving(false);
      }
    }
    if (!auth.signedIn) saveOnboarding(skip ? 'skipped' : 'completed', skip ? undefined : interest);
    setOpen(false);
    if (skip) {
      requestAnimationFrame(() => {
        const previous = trigger.current;
        const destination = previous?.isConnected ? previous : document.getElementById('page-content');
        destination?.focus({ preventScroll: true });
        trigger.current = null;
      });
    } else if(draft){
      window.location.replace(import.meta.env.BASE_URL)
    } else {
      navigate(accountMode && channel === 'web' ? '/notifications' : interests[interest].route);
    }
  }

  function next() {
    if (!seeded.current && !pref?.companion_interest && !sessionMask && !topics) {
      seeded.current = true;
      setSessionMask(interest === 'weekend' ? 4 : 0);
      setTopics(interest === 'weekend' ? 1 : interest === 'predictions' ? 2 : 0);
    }
    void advance(2);
  }

  if (!open) return null;
  return <aside className="first-visit-guide first-visit-setup" aria-labelledby="companion-title" data-step={step}>
    <header className="companion-header">
      <h2 id="companion-title" ref={title} tabIndex={-1}>
        {draft&&<small className="tt-step">{step} / {total} · TurboTears<progress max={total} value={step}/></small>}
        {t(step===1?'Ваш путеводитель по уик-энду':step===total?'Уведомления по вашему выбору':step===2?'Ваш гонщик':'За кого болеете?')}
      </h2>
      <button type="button" className="companion-close" aria-label={t(draft?'Пропустить всё':'Закрыть знакомство')} disabled={saving} onClick={() => void finish(true)}>
        {draft&&<span>{t('Пропустить всё')}</span>}
        <svg width="20"  height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><path d="m6 6 12 12M6 18 18 6" /></svg>
      </button>
    </header>
    <div className="companion-body" key={step} ref={body}>
      {step === 1 ? <>
        <p>{t('TurboTears подскажет время старта. В боте — напоминания, здесь — календарь, результаты и лиги.')}</p>
        <fieldset className="companion-choices">
          <legend>{t('Что вам интереснее?')}</legend>
          {Object.entries(interests).map(([value, item]) => <label key={value}>
            <input name="companion-interest" type="radio" checked={interest === value} onChange={() => setInterest(value as Interest)} />
            <span>{t(item.label)}</span>
          </label>)}
        </fieldset>
      </> : draft&&step<total ? <Suspense fallback={<p role="status">{t('Загрузка…')}</p>}><FanChoices draft={draft} identity={step===2} update={patch=>setDraft({...draft,...patch})}/></Suspense> : accountMode ? <>
        <p>{t('Выберите события и канал. Интервалы напоминаний можно изменить в настройках.')}</p>
        <fieldset className="companion-choices companion-choices-grid">
          <legend>{t('О чём напоминать')}</legend>
          {sessions.map(({ bit, label }) => <label key={bit}>
            <input name="companion-sessions" type="checkbox" value={bit} checked={Boolean(sessionMask & bit)} onChange={() => setSessionMask(value => value ^ bit)} />
            <span>{t(label)}</span>
          </label>)}
        </fieldset>
        <fieldset className="companion-choices companion-choices-grid">
          <legend>{t('Что ещё получать')}</legend>
          {notificationTopics.map(({ bit, label }) => <label key={bit}>
            <input name="companion-topics" type="checkbox" value={bit} checked={Boolean(topics & bit)} onChange={() => setTopics(value => value ^ bit)} />
            <span>{t(label)}</span>
          </label>)}
        </fieldset>
        <fieldset className="companion-choices">
          <legend><label htmlFor="companion-channel">{t('Куда отправлять')}</label></legend>
          <select id="companion-channel" name="companion-channel" value={channel}
            onChange={event => setChannel(event.target.value as Channel)}>
            {notificationChannels.filter(item => item.value !== 'telegram' || pref.telegram_linked).map(({ value, label }) =>
              <option key={value} value={value}>{t(label)}</option>)}
          </select>
          {channel === 'telegram' && <label>
            <input name="companion-sound" type="checkbox" checked={sound} onChange={event => setSound(event.target.checked)} />
            <span>{t('Со звуком')}</span>
          </label>}
        </fieldset>
      </> : !auth.signedIn ? <>
        <p>{t('Войдите, чтобы выбрать напоминания о гонках и практиках, итоги и прогнозы. Расписание и справочник доступны сразу.')}</p>
        <Link className="companion-sign-in" to="/account?returnPath=%2F"
          onClick={() => { saveOnboarding('completed', interest); setOpen(false); }}>{t('Войти для уведомлений')}</Link>
      </> : null}
      {loading && <p role="status">{t('Загружаем ваши настройки…')}</p>}
      {error && <p role="alert">{t(error)} {auth.signedIn && !pref && <button type="button" onClick={() => setAttempt(value => value + 1)}>{t('Повторить загрузку')}</button>}</p>}
    </div>
    <div className="first-visit-actions">
      {step > 1 && <button type="button" disabled={saving} onClick={() => void advance(step-1,true)}>{t('Назад')}</button>}
      {draft&&step<total&&<button type="button" disabled={saving} onClick={()=>void advance(step+1,true)}>{t('Пропустить')}</button>}
      <button type="button" className="first-visit-primary"  disabled={loading || saving || (step === total && auth.signedIn && !pref)}
        onClick={() => step===1?next():step<total?void advance(step+1):void finish(false)}>
        {t(step < total ? 'Дальше' : saving ? 'Сохраняем настройки…' : accountMode ? 'Сохранить' : 'Открыть раздел')}
      </button>
    </div>
  </aside>;
}
