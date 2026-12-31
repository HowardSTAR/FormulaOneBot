import { BetHeader, BetReview, ContestBet, Stake } from './PredictionBets';
import { oddsText, usableBets, type Betting, type Bets, type Wager } from './betting';
import { draftKey, stageDraft } from '../../helpers/predictionDraft';
import { TablePosition } from '../../components/TablePosition';
import { useLanguage as usePageLanguage } from '../../helpers/language';
import {CoinRules} from '../../components/CoinRules'
import type {Policy} from '../../components/coins'
import {paint,type Cosmetics} from '../../components/cosmetics'
import AvatarPortrait from '../profile/AvatarPortrait';
import type { Avatar } from '../profile/avatar';
import { SelectField } from '../../components/CustomSelect';
import { GlossaryText } from "../../components/GlossaryText";
import { DriverPicker, type PickerDriver } from "../../components/DriverPicker";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { GlassSwitch } from "../index/GlassSwitch";
import { HomeIcon } from "../index/HomeIcon";
import "../index/home-sections.css";
import "../index/home-controls.css";
import SupporterBadge from '../../components/SupporterBadge';
import { apiRequest } from "../../helpers/api";
import { getWebsiteUser, hasTelegramAuth, useAuthState } from "../../helpers/auth";
import "./predictions.css";
import "./prediction-slots.css";
import "../index/home-team-colors.css";
import { PersonalReview } from "./PersonalReview";
import { trackPrediction } from '../../helpers/analytics';
import { SeasonProgress } from './SeasonProgress';
import { LeaguePanel, StageScores } from './LeaguePanel';
import { useHeroData } from '../../context/useHeroData';
import { canEditPrediction } from './prediction-window';
import { ChampionshipForecast } from './ChampionshipForecast';
import { titleAnswersComplete, type ChampionshipContext, type TitleAnswers } from './championship';

type Driver = PickerDriver;
type Prediction = {
  sprint_pole_driver: string;
  sprint_winner_driver: string;
  pole_driver: string;
  winner_driver: string;
  second_driver: string;
  third_driver: string;
  fourth_driver: string;
  fifth_driver: string;
  fastest_lap_driver: string;
  first_retirement_driver: string;
  safety_car: boolean;
  championship?: TitleAnswers | null;
  points?: number | null;
  max_points?: number | null;
};
type CurrentResponse = {
  draft?: {version:number; picks?:Partial<Prediction>; bets?:Bets; championship?:TitleAnswers} | null;
  betting?: Betting | null;
  status: string;
  season: number;
  round: number | null;
  event_name?: string;
  deadline_utc?: string | null;
  opens_at_utc?: string | null;
  has_sprint: boolean;
  sprint_deadline_utc?: string | null;
  server_now_utc?: string;
  clockOffset?: number;
  is_open: boolean;
  race_day_exception?: boolean;
  profile: { display_name: string; completed: boolean };
  drivers: Driver[];
  prediction: Prediction | null;
  scoring_rules: ScoringRule[];
  championship?: ChampionshipContext | null;
};
type ScoringRule = { key: string; label: string; exact: number; offsets: [number, number, number] };
type HistoryItem = { stage_place: number; place_change?: number; coins?: number; season: number; round: number; event_name?: string; short_code: string; points: number; max_points: number };
type RoundColumn = { rewards?: Policy; season: number; round: number; event_name: string; short_code: string; max_points: number };
type LeaderboardEntry = {
  place: number;
  cosmetics?: Cosmetics;
  avatar?: Avatar;
  team?: string;
  public_profile?: boolean;
  published?: boolean;
  podiums: number;
  place_change?: number;
  user_id: number;
  display_name: string;
  supporter?: boolean;
  tier_name?: string;
  style?: { color: string };
  total_points: number;
  rounds_scored: number;
  wins: number;
  best_points: number;
  average_points: number;
  history: HistoryItem[];
};
type LeaderboardResponse = { season: number; entries: LeaderboardEntry[]; rounds: RoundColumn[]; current_user_id: number };

const EMPTY_PREDICTION: Prediction = {
  sprint_pole_driver: "",
  sprint_winner_driver: "",
  pole_driver: "",
  winner_driver: "",
  second_driver: "",
  third_driver: "",
  fourth_driver: "",
  fifth_driver: "",
  fastest_lap_driver: "",
  first_retirement_driver: "",
  safety_car: false,
};

const SPRINT_DRIVER_FIELDS: Array<{ key: keyof Prediction; label: string; marker: string }> = [
  { key: "sprint_pole_driver", label: "Спринт-поул", marker: "SP" },
  { key: "sprint_winner_driver", label: "Спринт-победа", marker: "S1" },
];

const BASE_DRIVER_FIELDS: Array<{ key: keyof Prediction; label: string; marker: string }> = [
  { key: "pole_driver", label: "Поул-позиция", marker: "P" },
  { key: "winner_driver", label: "Победитель", marker: "1" },
  { key: "second_driver", label: "2 место", marker: "2" },
  { key: "third_driver", label: "3 место", marker: "3" },
  { key: "fourth_driver", label: "4 место", marker: "4" },
  { key: "fifth_driver", label: "5 место", marker: "5" },
  { key: "fastest_lap_driver", label: "Лучший круг", marker: "FL" },
  { key: "first_retirement_driver", label: "Первый сход", marker: "DNF" },
];

function Countdown({deadline}: {deadline: number}) {
  const { t } = usePageLanguage();
  const [clock, tick] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.ceil((deadline - clock) / 1000);
  if (!Number.isFinite(seconds) || seconds <= 0) return null;
  const pad = (n: number) => String(n % 60).padStart(2, '0');
  return <span role="timer">{t("Осталось")} {Math.floor(seconds / 3600)}:{pad(Math.floor(seconds / 60))}:{pad(seconds)}</span>;
}

function deadlineText(value: string, locale: string, timeZone: string) {
  return new Intl.DateTimeFormat(locale, {
    timeZone, timeZoneName: 'short', year: 'numeric',
    day: "2-digit",
    month: "long",
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

function pointsLabel(points: number) {
  if (points === 1) return "1 балл";
  if (points >= 2 && points <= 4) return `${points} балла`;
  return `${points} баллов`;
}

export default function PredictionsPage() {
  const { t: translatePage } = usePageLanguage();
  const auth = useAuthState();
  if (!auth.loaded) return <p role="status">{translatePage("Проверяем вход…")}</p>;
  return <PredictionsContent key={auth.userId ?? String(auth.signedIn)} guest={!auth.signedIn} />;
}

function PredictionsContent({ guest }: { guest: boolean }) {
  const { t: translatePage, locale } = usePageLanguage();
  const { userTz } = useHeroData();
  const [searchParams] = useSearchParams();
  const requestedTab = searchParams.get('tab');
  const tab = !guest && ['leaderboard', 'history', 'leagues'].includes(requestedTab || '') ? requestedTab : 'form';
  const requestedYear = Number(searchParams.get('season'));
  const requestedSeason = Number.isInteger(requestedYear) && requestedYear >= 1950 && requestedYear <= 2100 ? requestedYear : undefined;
  const [stageRound, setStageRound] = useState(() => {
    const value = Number(searchParams.get('round'));
    return Number.isInteger(value) && value >= 1 && value <= 40 ? value : 0;
  });
  const [current, setCurrent] = useState<CurrentResponse | null>(null);
  const [clock, setClock] = useState(() => Date.now());
  const [entries, setEntries] = useState<LeaderboardEntry[]>([]);
  const [currentUserId, setCurrentUserId] = useState<number | null>(null);
  const [rules,policy]=useState<Policy>()
  useEffect(()=>{void apiRequest<Policy>('/api/hub/rules').then(policy).catch(()=>{})},[])
  const [selected, select] = useState<number>();
  const participant = entries.find(e => e.user_id === selected);
  const [reviewRound, setReviewRound] = useState<RoundColumn & { participant?: LeaderboardEntry } | null>(null);
  const [showAllStages, setShowAllStages] = useState(false);
  const [showStatistics, setShowStatistics] = useState(false);
  const [participantSearch, setParticipantSearch] = useState('');
  const [leaderboardSort, setLeaderboardSort] = useState('place');
  const [rounds, setRounds] = useState<RoundColumn[]>([]);
  const [leaderboardSeason, setLeaderboardSeason] = useState<number | null>(null);
  const [form, setForm] = useState<Prediction>(EMPTY_PREDICTION);
  const [bets, setBets] = useState<Bets>({});
  const book = current?.betting;
  const changeBet = (field:string, wager?:Wager) => setBets(prev => {
    const next = {...prev};
    if (wager) next[field] = wager;
    else delete next[field];
    return next;
  });
  const [displayName, setDisplayName] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showTelegramReminder, setShowTelegramReminder] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [currentData, leaderboardData, championship] = await Promise.all([
        apiRequest<CurrentResponse>(guest ? "/api/predictions/preview" : "/api/predictions/current"),
        guest ? Promise.resolve<LeaderboardResponse>({season: 0, entries: [], rounds: [], current_user_id: 0}) : apiRequest<LeaderboardResponse>("/api/predictions/leaderboard", {season:requestedSeason}),
        apiRequest<ChampionshipContext>('/api/predictions/championship').catch(() => null),
      ]);
      const serverTime = Date.parse(currentData.server_now_utc || '');
      const clockOffset = Number.isFinite(serverTime) ? serverTime - Date.now() : 0;
      setCurrent({ ...currentData, championship, clockOffset });
      setClock(Date.now());
      setDisplayName(currentData.profile.display_name || "");
      const loaded = currentData.prediction ? { ...EMPTY_PREDICTION, ...currentData.prediction } : { ...EMPTY_PREDICTION };
      const shared = currentData.draft;
      const sprint = !!currentData.has_sprint && Date.now()+clockOffset < Date.parse(currentData.sprint_deadline_utc || '');
      const restored = usableBets(currentData.betting,shared?.bets || {},sprint);
      if (shared?.picks && canEditPrediction(currentData, Date.now()+clockOffset)) {
        for(const [key,value] of Object.entries(shared.picks)){
          if(currentData.betting?.saved[key] || (key.startsWith('sprint_')&&!sprint))continue;
          if(key==='safety_car' && typeof value==='boolean') loaded.safety_car=value;
          else if(typeof value==='string' && currentData.drivers.some(d=>d.code===value))Object.assign(loaded,{[key]:value});
        }
        loaded.championship={...loaded.championship,...shared.championship};
        for(const [key,wager] of Object.entries(restored)){
          if(key!=='contest' && wager.choice!==String(key==='safety_car'?Number(loaded.safety_car):loaded[key as keyof Prediction])) delete restored[key];
        }
        setNotice(Object.keys(restored).length!==Object.keys(shared.bets||{}).length
          ? 'Черновик восстановлен. Ставки с устаревшими условиями сняты, проверьте выбор.'
          : 'Черновик восстановлен. Изменения ещё не отправлены.');
      }
      setBets(restored);
      if (championship?.status === 'ok' && canEditPrediction(currentData, Date.now() + clockOffset)) {
        const valid: TitleAnswers = {};
        for (const kind of ['drivers', 'constructors'] as const) {
          const answer = loaded.championship?.[kind];
          if (answer && championship[kind].some(c => c.id === answer.id)) valid[kind] = answer;
        }
        loaded.championship = valid;
      }
      setForm(loaded);
      if (!guest && currentData.round && !currentData.prediction && !shared?.picks) {
        try {
          const draft = JSON.parse(sessionStorage.getItem(draftKey(leaderboardData.current_user_id, currentData.season, currentData.round)) || 'null');
          if (draft && typeof draft === 'object' && canEditPrediction(currentData, Date.now() + clockOffset)) {
            const safe = { ...EMPTY_PREDICTION };
            for (const key of Object.keys(EMPTY_PREDICTION) as Array<keyof typeof EMPTY_PREDICTION>) {
              if (key.startsWith('sprint_') && !(Date.now() + clockOffset < Date.parse(currentData.sprint_deadline_utc || ''))) continue;
              if (key === 'safety_car') safe.safety_car = draft.safety_car === true;
              else if (typeof draft[key] === 'string' && currentData.drivers.some(d => d.code === draft[key])) Object.assign(safe, {[key]: draft[key]});
            }
            setForm(safe);
            if (draft.championship && typeof draft.championship === 'object') {
              const restored: TitleAnswers = {};
              for (const kind of ['drivers', 'constructors'] as const) {
                const choice = draft.championship[kind];
                if (typeof choice?.yes === 'boolean' && championship?.[kind].some(c => c.id === choice.id)) restored[kind] = { id: choice.id, yes: choice.yes };
              }
              setForm({ ...safe, championship: restored });
            }
            setNotice('Черновик восстановлен только в форме, он ещё не отправлен. Можно изменить выбор и нажать «Отправить прогноз».');
          }
        } catch { /* Storage may be unavailable in private browsing. */ }
      }
      setEntries(leaderboardData.entries || []);
      setCurrentUserId(leaderboardData.current_user_id);
      setRounds(leaderboardData.rounds || []);
      setLeaderboardSeason(leaderboardData.season || null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось загрузить прогнозы");
    } finally {
      setLoading(false);
    }
  }, [guest, requestedSeason]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (!current) return;
    const offset = current.clockOffset ?? 0;
    const opens = Date.parse(current.opens_at_utc || '');
    const closes = Date.parse(current.deadline_utc || '');
    const sprint = Date.parse(current.sprint_deadline_utc || '');
    const boundary = current.is_open ? closes : opens;
    const last = clock + offset;
    const next = [boundary, current.is_open ? sprint : NaN]
      .filter(time => time > last).sort((a, b) => a - b)[0];
    if (!Number.isFinite(next)) return;
    const refresh = () => {
      const now = Date.now() + offset;
      setClock(Date.now());
      if (now >= boundary) {
        void load();
      } else if (current.is_open && last < sprint && now >= sprint) {
        setBets(prev => Object.fromEntries(Object.entries(prev).filter(([key])=>!key.startsWith('sprint_'))));
        // Only the saved sprint counts. Keep unsent GP choices editable.
        setForm(value => ({
          ...value,
          sprint_pole_driver: current.prediction?.sprint_pole_driver ?? '',
          sprint_winner_driver: current.prediction?.sprint_winner_driver ?? '',
        }));
      }
    };
    const resume = () => { if (!document.hidden) refresh(); };
    const delay = Math.min(2147483647, Math.max(0, next - Date.now() - offset));
    const timer = window.setTimeout(refresh, delay);
    document.addEventListener('visibilitychange', resume);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', resume);
    };
  }, [clock, current, load]);
  useEffect(() => {
    if (!guest && current?.round && tab === 'form') trackPrediction('prediction_view',current.season,current.round);
  }, [guest,current?.season,current?.round,tab]);
  const editPrediction = (patch: Partial<Prediction>) => {
    if (!guest && current?.round) trackPrediction('prediction_start',current.season,current.round);
    for(const key of Object.keys(patch) as (keyof Prediction)[]){
      if(bets[key] && form[key]!==patch[key]) changeBet(key);
    }
    setForm(value => ({...value,...patch}));
  };

  useEffect(() => {
    if (hasTelegramAuth()) return;
    let active = true;
    void getWebsiteUser().then((user) => {
      if (active) setShowTelegramReminder(Boolean(user && !user.telegram_id));
    });
    return () => { active = false; };
  }, []);

  const selectedTopFive = useMemo(
    () => new Set([form.winner_driver, form.second_driver, form.third_driver, form.fourth_driver, form.fifth_driver].filter(Boolean)),
    [form],
  );

  const refreshOdds = async () => {
    if (!current?.round || guest) return;
    setSaving(true);
    setError('');
    try {
      const updated = await apiRequest<CurrentResponse>('/api/predictions/current');
      if (updated.season!==current.season || updated.round!==current.round || !updated.is_open
          || updated.draft?.version!==current.draft?.version) {
        setError('Прогноз изменён в другом окне или приём закрыт. Загрузите данные заново.');
        return;
      }
      const sprint = !!updated.has_sprint && Date.now()+(current.clockOffset??0)<Date.parse(updated.sprint_deadline_utc||'');
      const valid = usableBets(updated.betting, bets, sprint);
      setBets(valid);
      setCurrent(prev=>prev ? {...prev,betting:updated.betting} : prev);
      setNotice(Object.keys(valid).length<Object.keys(bets).length
        ? 'Ставки с устаревшими коэффициентами сняты. Проверьте выбор.'
        : 'Коэффициенты обновлены.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось загрузить прогнозы');
    } finally {setSaving(false);}
  };
  const saveName = async () => {
    setSaving(true);
    setError("");
    try {
      const profile = await apiRequest<{ display_name: string; completed: boolean }>(
        "/api/predictions/profile",
        { display_name: displayName },
        "POST",
      );
      setCurrent((value) => value ? { ...value, profile } : value);
      setDisplayName(profile.display_name);
      if (!current?.profile.display_name && book?.active) await refreshOdds();
      setNotice("Имя участника сохранено");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось сохранить имя");
    } finally {
      setSaving(false);
    }
  };

  const saveDraft = async () => {
    if (!current?.draft || !current.round) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const draft = await apiRequest<{version:number}>('/api/predictions/draft', {
        season:current.season, round:current.round, version:current.draft.version, bets,
        picks:Object.fromEntries(Object.keys(EMPTY_PREDICTION).map(key=>[key,form[key as keyof Prediction]])),
        championship:Object.fromEntries(Object.entries(form.championship||{}).map(([k,a])=>[k,{id:a.id,yes:a.yes}])),
      }, 'POST');
      setCurrent(prev=>prev && prev.round===current.round && prev.season===current.season ? {...prev,draft} : prev);
      setNotice('Черновик сохранён. Продолжить в боте можно по команде /predict. Монеты не списаны.');
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось сохранить черновик');
    } finally {setSaving(false);}
  };
  const savePrediction = async () => {
    if (!canEditPrediction(current, Date.now() + (current?.clockOffset ?? 0))) { void load(); return; }
    if (guest && current) {
      try {
        if (!current.round) return;
        stageDraft(current.season, current.round, form);
        window.location.assign('/account?returnTo=predictions');
      } catch { setError('Не удалось сохранить черновик в браузере. Войдите в аккаунт перед заполнением.'); }
      return;
    }
    setSaving(true);
    setError("");
    setNotice("");
    try {
      await apiRequest("/api/predictions/current", {
        ...form, draft_version:current?.draft?.version, bet_version:book?.version, bets, season: current?.season, round: current?.round,
        championship: current?.championship?.status === 'ok' ? form.championship || {} : null,
      }, "POST");
      try { if (currentUserId && current?.round) sessionStorage.removeItem(draftKey(currentUserId, current.season, current.round)); } catch { /* optional browser storage */ }
      setNotice(Object.keys(bets).length ? 'Прогноз и ставки приняты. Изменить можно только позиции без ставок.' : current?.race_day_exception ? "Прогноз сохранён. Его можно изменить до старта гонки." : "Прогноз сохранён. Его можно изменить до закрытия приёма.");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message==='Insufficient balance'?'Недостаточно TT Coins':e.message : "Не удалось сохранить прогноз");
    } finally {
      setSaving(false);
    }
  };

  const now = clock + (current?.clockOffset ?? 0);
  const sprintOpen = current?.has_sprint && now < Date.parse(current.sprint_deadline_utc || '');
  const driverFields = sprintOpen
    ? [...SPRINT_DRIVER_FIELDS, ...BASE_DRIVER_FIELDS]
    : BASE_DRIVER_FIELDS;
  const groups = [
    ...(current?.has_sprint ? [{ id: 'sprint', title: 'Спринт', fields: SPRINT_DRIVER_FIELDS }] : []),
    { id: 'qualifying', title: 'Квалификация', fields: BASE_DRIVER_FIELDS.filter(({key})=> key === 'pole_driver') },
    { id: 'finish', title: 'Финишная пятёрка', fields: BASE_DRIVER_FIELDS.filter(({ key }) => ['winner_driver', 'second_driver', 'third_driver', 'fourth_driver', 'fifth_driver'].includes(key)) },
    { id: 'events', title: 'Другие события', fields: BASE_DRIVER_FIELDS.filter(({ key }) => ['fastest_lap_driver', 'first_retirement_driver'].includes(key)) },
  ];
  const formComplete = driverFields.every(({ key }) => Boolean(form[key])) && titleAnswersComplete(current?.championship, form.championship || {});
  const visibleRounds = [...rounds].sort((a,b) => b.round-a.round).slice(0, showAllStages ? rounds.length : 3);
  const visibleEntries = entries.filter(entry => entry.display_name.toLocaleLowerCase('ru').includes(participantSearch.trim().toLocaleLowerCase('ru')))
    .sort((a, b) => leaderboardSort === 'wins' ? b.wins - a.wins || a.place - b.place : leaderboardSort === 'average' ? b.average_points - a.average_points || a.place - b.place : a.place - b.place);
  const editable = canEditPrediction(current, now) && !!current?.drivers.length;
  const feedbackBelow=!!current?.draft && current.profile.completed && !!current.drivers.length && tab==='form' && !loading;
  const sectionItems = ([
    { id: 'form', label: 'Мой прогноз', icon: 'predictions' },
    { id: 'leaderboard', label: 'Турнирная таблица', icon: 'results' },
    { id: 'history', label: 'Мой сезон', icon: 'history' },
    { id: 'leagues', label: 'Лиги друзей', icon: 'social' },
  ] as const).filter(item => !guest || item.id === 'form').map(item => {
    const params = new URLSearchParams(searchParams);
    params.set('tab', item.id);
    return { ...item, to: `?${params}${window.location.hash}` };
  });
  const revealMyRow = () => {
    setParticipantSearch('');
    requestAnimationFrame(() => {
      const row = document.getElementById('prediction-my-row');
      row?.scrollIntoView({ block: 'center', inline: 'start', behavior: 'instant' });
      row?.focus({ preventScroll: true });
    });
  };
  const filledFields = driverFields.filter(({ key }) => Boolean(form[key])).length;
  const beforeOpening = Date.parse(current?.opens_at_utc || '') > now;
  const boundary = beforeOpening ? current?.opens_at_utc : current?.deadline_utc;

  const delta = (n?: number) => n ? (n > 0 ? '↑' : '↓') + Math.abs(n) : '';
  return (
    <main className="predictions-page" aria-labelledby="predictions-title">
      <header className="predictions-hero">
        <div>
          <h1 id="predictions-title">{translatePage("Прогнозы")}</h1>
          <p><GlossaryText>{current?.race_day_exception ? translatePage("Сегодня прогнозы доступны до старта гонки. Чем точнее позиция — тем больше баллов.") : translatePage("Прогноз на топ-5 закрывается в момент старта квалификации Гран-при.")}</GlossaryText></p>
        {current?.status === "ok" && (
          <div className={`predictions-deadline ${current.is_open ? "is-open" : "is-closed"}`}>
            <HomeIcon name="clock" /><div><span>{current.is_open ? translatePage("Приём открыт до") : beforeOpening ? translatePage("Приём откроется") : translatePage("Приём закрыт")}</span>
            <strong>{boundary ? deadlineText(boundary, locale, userTz) : translatePage("Время уточняется")}</strong>
            {current.is_open && boundary && <Countdown deadline={Date.parse(boundary) - (current.clockOffset ?? 0)} />}
            </div>
          </div>
        )}
        </div>
        <div className="predictions-podium home-podium-preview" aria-hidden="true"><span>2</span><span>1</span><span>3</span></div>
      </header>

      {current?.status === 'ok' && !current.is_open && !beforeOpening && <aside className="predictions-message">
        <strong>{translatePage("Этот этап уже закрыт для новых прогнозов")}</strong>
        <p>{translatePage("Приём следующего этапа откроется с началом его первой практики.")}</p>
        <Link className="ui-action-link" to="/season" data-analytics-action="calendar_open">{translatePage("Посмотреть ближайший уик-энд →")}</Link>
      </aside>}

      {guest && <aside className="predictions-message">
        <strong>{translatePage("Мой прогноз — знакомство без регистрации")}</strong>
        <p>{translatePage("Посмотрите правила и пример личного разбора. Выбор пилотов доступен только в период приёма — одинаково для гостей и участников. Для отправки понадобится вход.")}</p>
        <details><summary>{translatePage("Пример разбора")}</summary><p>{translatePage("Пример, не ваш результат: победитель угадан точно — 8 баллов. Если данных о первом сходе ещё нет, пункт ожидает подтверждения, а не считается ошибкой.")}</p></details>
        {window.location.hash.startsWith('#invite=') && <p>{translatePage("Вас пригласили в приватную лигу. ")}<Link to={`/account?returnTo=leagues${window.location.hash}`}>{translatePage("Войдите, чтобы принять приглашение")}</Link>{translatePage(". Автоматически вступать в лигу вы не будете.")}</p>}
      </aside>}

      {!guest && <div className="predictions-section-bar"><GlassSwitch className="predictions-tabs" label={translatePage("Разделы прогнозов")} selected={tab || 'form'} items={sectionItems} replace /></div>}

      {tab === 'history' && <SeasonProgress />}
      {tab === 'leagues' && current && (current.profile.completed ? <LeaguePanel /> : <section className="prediction-name-card">
        <h3>{translatePage("Как вас называть в лиге?")}</h3>
        <p>{translatePage("Участники увидят это имя и ваши очки, но не ответы прогнозов. Приглашение сохранено; вступление вы подтвердите следующим шагом.")}</p>
        <div className="prediction-name-row"><input aria-label={translatePage("Имя участника лиги")} name="leagueDisplayName" autoComplete="nickname" value={displayName} onChange={event => setDisplayName(event.target.value)} maxLength={40} placeholder={translatePage("Например, Alex Racing")} /><button disabled={saving || displayName.trim().length < 2} onClick={() => void saveName()}>{saving ? translatePage("Сохраняем…") : translatePage("Сохранить имя и продолжить")}</button></div>
      </section>)}

      {error && !feedbackBelow && <div className="predictions-message is-error" role="alert"><p>{translatePage(error)}</p><button type="button" disabled={saving} onClick={() => void load()}>{translatePage("Повторить загрузку")}</button></div>}
      {notice && !feedbackBelow && <div className="predictions-message is-success" role="status">{translatePage(notice)}</div>}
      {loading && <div className="predictions-loading" role="status">{translatePage("Загрузка данных этапа…")}</div>}

      {!loading && current && current.status !== 'ok' && tab === 'form' && <section className="predictions-empty">
        <HomeIcon name="calendar" /><h2>{translatePage("Ждём следующий этап")}</h2>
        <p>{translatePage("Когда появится новый этап для прогнозов, здесь откроется форма.")}</p>
        <Link className="ui-action-link" to="/season">{translatePage("Календарь сезона")}<HomeIcon name="chevronRight" /></Link>
      </section>}

      {!loading && current?.status === 'ok' && tab === "form" && (
        <section className="prediction-form-shell">
          <div className="prediction-round-title">
            <div><span>{translatePage("Этап ")}{current.round ?? "—"} · {current.season}</span><h2>{current.event_name || translatePage("Следующий Гран-при")}</h2></div>
            {current.profile.completed && current.drivers.length > 0 && <span className="prediction-completion">{current.prediction && !editable ? translatePage("Ваш прогноз") : translatePage("Выбрано {{0}} из {{1}} пилотов", [(filledFields), (driverFields.length)])}</span>}
          </div>

          {rules&&<CoinRules rules={rules}/>}
          {editable && current.profile.completed && <progress className="forecast-progress" aria-label={translatePage("Выбор пилотов")} value={filledFields} max={driverFields.length} />}
          {!current.drivers.length && <p className="predictions-message" role="status">{translatePage("Состав пилотов на этот сезон ещё не опубликован.")}</p>}
          {current.has_sprint && current.drivers.length > 0 && <p className="predictions-message">{translatePage("Прогноз на спринт закрывается в начале спринт-квалификации.")} {current.sprint_deadline_utc && deadlineText(current.sprint_deadline_utc, locale, userTz)}</p>}
          {!current.profile.completed && <ChampionshipForecast context={current.championship} season={current.season} drivers={current.drivers} answers={{}} conditionsOnly
            open={searchParams.get('championship') === '1'} onChange={() => {}} />}
          {!current.drivers.length && !current.prediction ? null : !current.profile.completed ? (
            <div className="prediction-name-card">
              <h3>{translatePage("Имя участника")}</h3>
              <p>{translatePage("Оно будет отображаться в общей турнирной таблице.")}</p>
              <div className="prediction-name-row">
                <input
                  aria-label={translatePage("Имя участника")}
                  name="predictionDisplayName"
                  autoComplete="nickname"
                  value={displayName}
                  onChange={(event) => setDisplayName(event.target.value)}
                  maxLength={40}
                  placeholder={translatePage("Например, Alex Racing")}
                />
                <button disabled={saving || displayName.trim().length < 2} onClick={() => void saveName()}>
                  {saving ? translatePage("Сохраняем…") : translatePage("Сохранить имя")}
                </button>
              </div>
            </div>
          ) : (
            <>
              <div className="prediction-profile-line">
                <span>{translatePage("Участник")}</span>
                <strong>{current.profile.display_name}</strong>
                {!guest && <button onClick={() => setCurrent({ ...current, profile: { ...current.profile, completed: false } })}>{translatePage("Изменить")}</button>}
              </div>

              {book && <BetHeader book={book} refresh={refreshOdds} busy={saving}/>}
              <div className="prediction-grid">
                {groups.map(group => <section className={`prediction-choice-group prediction-choice-group--${group.id}`} key={group.id} aria-labelledby={`prediction-group-${group.id}`}>
                  <h3 id={`prediction-group-${group.id}`}>{translatePage(group.title)}</h3>
                  <div className="prediction-choice-list">
                    {group.fields.map(({ key, label, marker }) => {
                      const choice=String(form[key] ?? '');
                      const locked=book?.saved[key];
                      const closed=!editable || (group.id==='sprint' && !sprintOpen);
                      const prices=closed?undefined:book?.prices[key];
                      return <div key={key} className="tt-bet-slot">
                        <DriverPicker label={translatePage(label)} marker={marker} variant="slot" season={current.season}
                          value={choice} disabled={closed || !!locked || saving} onChange={code => editPrediction({ [key]: code })}
                          drivers={current.drivers.map(driver => ({ ...driver,
                            odds:locked ? locked.choice===driver.code ? locked.odds : undefined : prices?.[driver.code],
                            disabled: group.id === 'finish' && selectedTopFive.has(driver.code) && form[key] !== driver.code,
                          }))} />
                        {book&&<Stake book={book} bets={bets} change={changeBet} field={key} choice={choice} price={prices?.[choice]}
                          name={current.drivers.find(d=>d.code===choice)?.name||choice}/>}
                      </div>;
                    })}
                  </div>
                  {group.id === 'events' && <fieldset className="prediction-safety-car" disabled={!editable||!!book?.saved.safety_car||saving}>
                    <legend><GlossaryText>{translatePage("Машина безопасности")}</GlossaryText></legend>
                    <div className="tt-safety">
                      {[true,false].map(value=>{
                        const code=String(Number(value));
                        const fixed=book?.saved.safety_car;
                        const price=fixed ? fixed.choice===code ? fixed.odds : null : book?.prices.safety_car?.[code];
                        return <button type="button" key={code} className={form.safety_car===value?'active':''} aria-pressed={form.safety_car===value}
                          onClick={()=>editPrediction({safety_car:value})}>{translatePage(value?'Да':'Нет')} {price&&oddsText(price,locale)}</button>;
                      })}
                      {book&&<Stake book={book} bets={bets} change={changeBet} field="safety_car" name={translatePage(form.safety_car?'Да':'Нет')}
                        choice={String(Number(form.safety_car))} price={book.prices.safety_car?.[Number(form.safety_car)]}/>}
                    </div>
                  </fieldset>}
                </section>)}
              </div>

              {editable && book?.active && <ContestBet book={book} bets={bets} change={changeBet}/>}
              <ChampionshipForecast context={current.championship} season={current.season} drivers={current.drivers} answers={form.championship || {}} disabled={!editable} conditionsOnly={!editable}
                open={searchParams.get('championship') === '1'} onChange={championship => editPrediction({ championship })} />
              {current.championship?.status === 'unavailable' && <p className="predictions-message">{translatePage("Условия титула временно недоступны. Основной прогноз можно сохранить.")}</p>}
              {feedbackBelow && (error||notice) && <div className="tt-form-feedback" role={error?'alert':'status'}>
                {translatePage(error||notice)}
                {error && <button type="button" disabled={saving} onClick={()=>void load()}>{translatePage('Повторить загрузку')}</button>}
              </div>}
              <div className="prediction-submit-row">
                <p>{beforeOpening ? translatePage("Приём ещё не открыт. Заполнение и редактирование станут доступны после открытия; прогноз не отправлен автоматически.") : guest ? translatePage("Это только черновик в вашем браузере. Для участия нужно войти и отправить прогноз в период приёма.") : current.is_open
                  ? current.race_day_exception ? translatePage("После старта гонки сервер заблокирует любые изменения.") : translatePage("Прогноз на топ-5 закрывается в момент старта квалификации Гран-при.")
                  : translatePage("Прогноз доступен только для просмотра.")}</p>
                {editable&&current.draft&&<button type="button" className="tt-unbet" disabled={saving} onClick={()=>void saveDraft()}>{translatePage('Сохранить черновик')}</button>}
                {book&&Object.keys(bets).length>0 ? <BetReview book={book} bets={bets} clear={()=>setBets({})}
                  submit={()=>void savePrediction()} disabled={!editable || !formComplete || saving || !current.round}/> :
                <button data-analytics-action="prediction_submit" disabled={!editable || (!guest && !formComplete) || saving || !current.round} onClick={() => void savePrediction()}>
                  {saving ? translatePage("Сохраняем…") : !editable ? beforeOpening ? translatePage("Приём ещё не открыт") : translatePage("Приём закрыт") : guest ? translatePage("Войти и сохранить черновик") : current.prediction ? translatePage("Обновить прогноз") : translatePage("Отправить прогноз")}
                </button>}
              </div>
            </>
          )}
        </section>
      )}

      {!loading && tab === "leaderboard" && (
        <section className="prediction-leaderboard">
          <div className="prediction-stage-panel">
            <label className="prediction-stage-filter">{translatePage("Рейтинг этапа ")}<SelectField value={stageRound} onChange={e => setStageRound(Number(e))}>
              <option value={0}>{translatePage("Выберите этап")}</option>{rounds.map(r => <option key={r.round} value={r.round}>{r.event_name}</option>)}
            </SelectField></label>
            {stageRound > 0 && <StageScores entries={entries} round={stageRound} rewards={rounds.find(r=>r.round===stageRound)?.rewards} />}
          </div>
          <div className="prediction-leaderboard-title">
            <div>
              <span>{translatePage("Зачёт сезона · ")}{leaderboardSeason ?? current?.season}</span>
              <h2>{translatePage("Турнирная таблица")}</h2>
            </div>
            <div className="prediction-table-options"><button aria-pressed={showStatistics} onClick={() => setShowStatistics(v => !v)}>{translatePage("Статистика")}</button><button aria-pressed={showAllStages} onClick={() => setShowAllStages(v => !v)}>{showAllStages ? translatePage("Последние 3 этапа") : translatePage("Показать все этапы")}</button></div>
          </div>
          <div className="prediction-table-tools">
            <label className="prediction-participant-search"><span className="prediction-hidden">{translatePage("Найти участника")}</span><input type="search" name="participant" autoComplete="off" placeholder={translatePage("Имя участника…")} value={participantSearch} onChange={event => setParticipantSearch(event.target.value)} /></label>
            <label className="prediction-sort">{translatePage("Сортировка")}<SelectField value={leaderboardSort} onChange={value => setLeaderboardSort(value)}><option value="place">{translatePage("По месту")}</option><option value="wins">{translatePage("По победам")}</option><option value="average">{translatePage("По среднему баллу")}</option></SelectField></label>
            {entries.some(entry => entry.user_id === currentUserId) && <button type="button" className="prediction-find-me" onClick={revealMyRow}>{translatePage("Моя строка")}</button>}
          </div>
          {participant && <section className="forecast-history">
            <header>{participant.user_id===currentUserId||participant.public_profile?<Link to={participant.user_id===currentUserId?"/profile":`/profile/${participant.user_id}?season=${leaderboardSeason}`}>{participant.display_name} ↗</Link>:<strong>{participant.display_name}</strong>}
              <button onClick={() => select(undefined)}>{translatePage("Закрыть")}</button></header>
            {participant.history.length === 0 && <p>{translatePage("Нет результатов")}</p>}
            {[...participant.history].reverse().map(h => {
              const event = rounds.find(r => r.round === h.round);
              const label = <><span>{h.event_name} {delta(h.place_change)}</span><b>#{h.stage_place} · {h.points} {translatePage("баллов")} {h.coins != null && `· ${h.coins} TT`}</b></>;
              return event && (participant.published || participant.user_id === currentUserId)
                ? <button key={h.round} onClick={() => setReviewRound({...event, participant: participant.user_id === currentUserId ? undefined : participant})}>{label}</button>
                : <div key={h.round}>{label}</div>;
            })}
          </section>}
          <p className="prediction-leaderboard-hint">{translatePage("Выберите имя для истории этапов. Стрелки показывают изменение места в сезоне.")}</p>
          <div className="prediction-leaderboard-scroll" role="region" aria-label={translatePage("Турнирная таблица прогнозов")} tabIndex={0}>
            <table>
              <caption className="prediction-hidden">{translatePage("Зачёт прогнозов сезона ")}{leaderboardSeason ?? current?.season}{translatePage(". Баллы этапов в вашей строке открывают личный разбор.")}</caption>
              <thead>
                <tr>
                  <th scope="col" className="is-place">{translatePage("Место")}</th>
                  <th scope="col" className="is-name">{translatePage("Участник")}</th>
                  <th scope="col" className="is-total">{translatePage("Баллы")}</th>
                  {showStatistics && <><th scope="col">{translatePage("Побед")}</th><th scope="col">{translatePage("Подиумы")}</th><th scope="col">{translatePage("Лучший")}</th><th scope="col">{translatePage("Средний")}</th><th scope="col">{translatePage("Этапы")}</th></>}
                  {visibleRounds.map((roundInfo) => (
                    <th scope="col" key={`${roundInfo.season}-${roundInfo.round}`} title={roundInfo.event_name}>
                      <abbr title={roundInfo.event_name}>{roundInfo.short_code}</abbr>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {visibleEntries.map((entry) => {
                  const stagePoints = new Map(
                    entry.history.map((item) => [`${item.season}-${item.round}`, item.points]),
                  );
                  return (
                    <tr key={entry.user_id} style={entry.cosmetics?.highlight ? { '--row-paint': entry.cosmetics.highlight.color } as React.CSSProperties : undefined} data-highlight={entry.cosmetics?.highlight ? 'equipped' : undefined} id={entry.user_id === currentUserId ? 'prediction-my-row' : undefined} tabIndex={entry.user_id === currentUserId ? -1 : undefined} className={entry.user_id === currentUserId ? "is-current-user" : undefined}>
                      <td className="is-place"><TablePosition place={entry.place} /><small>{delta(entry.place_change)}</small></td>
                      <th scope="row" className="is-name"><button className="forecast-name" onClick={() => {select(entry.user_id); requestAnimationFrame(() => document.querySelector('.forecast-history')?.scrollIntoView({block:'center'}));}} style={{ ...paint(entry.cosmetics),color: ({red:'var(--design-accent)',blue:'var(--design-wet)',gold:'var(--design-rating-outline)',mint:'var(--design-scale-high)'} as Record<string,string>)[entry.style?.color || ''] || 'inherit' }}>{entry.avatar && <span className="home-member-frame"><AvatarPortrait avatar={entry.avatar} gear={entry.cosmetics} /></span>}<span>{entry.display_name}{entry.cosmetics?.title&&<small>{locale==='en-GB'?entry.cosmetics.title.english:entry.cosmetics.title.name}</small>}{entry.team && <small>{entry.team}</small>}</span>{entry.supporter && <SupporterBadge tierName={entry.tier_name} />}</button>{entry.user_id === currentUserId && <small className="prediction-you">{translatePage("Это вы")}</small>}</th>
                      <td className="is-total"><strong>{entry.total_points}</strong></td>
                      {showStatistics && <><td>{entry.wins}</td><td>{entry.podiums}</td><td>{entry.best_points}</td><td>{entry.average_points.toFixed(1)}</td><td>{entry.rounds_scored}</td></>}
                      {visibleRounds.map((roundInfo) => {
                        const points = stagePoints.get(`${roundInfo.season}-${roundInfo.round}`);
                        return (
                          <td key={`${roundInfo.season}-${roundInfo.round}`} title={roundInfo.event_name}>
                            {entry.user_id === currentUserId && points !== undefined
                              ? <button className="prediction-own-score" data-analytics-action="review_open" aria-label={translatePage("Мой прогноз: {{0}}, этап {{1}}, {{2}} баллов", [(roundInfo.event_name), (roundInfo.round), (points)])} onClick={() => setReviewRound(roundInfo)}>{points}</button>
                              : points ?? "—"}
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          {entries.length > 0 && !visibleEntries.length && <p className="prediction-search-empty" role="status">{translatePage("Участник не найден. Попробуйте другое имя.")}</p>}
          {!entries.length && <div className="predictions-loading">{translatePage("Турнирная таблица пока пуста.")}</div>}
        </section>
      )}
      {showTelegramReminder && (
        <aside className="predictions-telegram-reminder">
          <div>
            <strong>{translatePage("Telegram не привязан")}</strong>
            <span>{translatePage("Прогнозы доступны полностью. Привяжите Telegram только если хотите получать уведомления о результатах.")}</span>
          </div>
          <Link className="ui-action-link" to="/account">{translatePage("Привязать Telegram")}</Link>
        </aside>
      )}

      {Boolean(current?.scoring_rules?.length) && <details className="prediction-rules" id="rules" open={window.location.hash === '#rules'} ref={node => {
        if (node && window.location.hash === '#rules' && !node.dataset.visited) {
          node.dataset.visited = '1';
          node.querySelector('summary')?.focus();
          node.scrollIntoView({ block: 'start' });
        }
      }}>
        <summary>
          <span>{translatePage("Как начисляются баллы")}</span>
          <strong>{translatePage("До 37 баллов · со спринтом 43")}</strong>
        </summary>
        {rules&&<CoinRules rules={rules}/>}
        <div className="prediction-rules-scroll" role="region" aria-label={translatePage("Правила начисления баллов")} tabIndex={0}>
          <table>
            <thead>
              <tr>
                <th>{translatePage("Категория")}</th>
                <th>{translatePage("Точное попадание")}</th>
                <th>{translatePage("Ошибка на 1 место")}</th>
                <th>{translatePage("Ошибка на 2 места")}</th>
                <th>{translatePage("Ошибка на 3 места")}</th>
              </tr>
            </thead>
            <tbody>
              {(current?.scoring_rules || []).map((rule) => (
                <tr key={rule.key}>
                  <th><GlossaryText>{translatePage(rule.label)}</GlossaryText></th>
                  <td>{pointsLabel(rule.exact)}</td>
                  {rule.offsets.map((points, index) => (
                    <td key={index} className={points ? "" : "is-zero"}>{pointsLabel(points)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>}

      {reviewRound && <PersonalReview participant={reviewRound.participant} key={`${reviewRound.season}-${reviewRound.round}`} season={reviewRound.season} round={reviewRound.round} onClose={() => setReviewRound(null)} />}
    </main>
  );
}
