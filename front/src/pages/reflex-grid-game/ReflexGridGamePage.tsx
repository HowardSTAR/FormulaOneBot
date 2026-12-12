import { useLanguage as usePageLanguage } from '../../helpers/language';
import { createPortal } from "react-dom";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { GameLeaderboardPrompt } from "../../components/GameLeaderboardPrompt";
import { GlassSwitch } from "../index/GlassSwitch";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { useAuthState } from "../../helpers/auth";
import { ApiError } from "../../helpers/api";
import { moveGameGlass, leaveGameGlass } from "../../helpers/gameGlassPointer";
import { GameExit } from "../../components/GameExit";
import { homeSectionPath } from "../../helpers/homeSections";
import { hapticImpact, hapticSelection } from "../../helpers/telegram";
import { apiRequest } from "../../helpers/api";
import { useGameLight } from "../../hooks/useGameLight";
import { usePageScrollLock } from "../../hooks/usePageScrollLock";
import "../games.css";

type GameMode = "timed" | "endless";
type Difficulty = "easy" | "medium" | "hard";
type GameStatus = "idle" | "running" | "finished";

type LeaderboardProfile = {
  display_name: string;
  participate: boolean;
  prompt_seen: boolean;
};

type ReflexLeaderboardEntry = {
  place: number;
  player_id: string;
  name: string;
  score: number;
  time_ms: number;
  mode: GameMode;
  difficulty: Difficulty;
  is_me: boolean;
};

type ReflexLeaderboardResponse = {
  entries: ReflexLeaderboardEntry[];
  me: ReflexLeaderboardEntry | null;
};

const MODE_OPTIONS: { id: GameMode; label: string }[] = [
  { id: "timed", label: "По времени (10 сек)" },
  { id: "endless", label: "Бесконечный (10 плиток)" },
];

const DIFFICULTY_OPTIONS: { id: Difficulty; label: string; size: number }[] = [
  { id: "easy", label: "Простой 3x3", size: 3 },
  { id: "medium", label: "Средний 4x4", size: 4 },
  { id: "hard", label: "Сложный 5x5", size: 5 },
];

const TIMED_DURATION_MS = 10_000;
const ENDLESS_TARGET = 10;

function formatSecondsMs(ms: number): string {
  return (ms / 1000).toFixed(3);
}

function formatRemaining(ms: number): string {
  return `${Math.max(0, ms / 1000).toFixed(1)}с`;
}

function pickNextTile(total: number, current: number | null): number {
  if (total <= 1) return 0;
  let next = Math.floor(Math.random() * total);
  while (current != null && next === current) {
    next = Math.floor(Math.random() * total);
  }
  return next;
}

function ReflexGridGamePage() {
  const { t: translatePage } = usePageLanguage();
  const resultDialog = useRef<HTMLDialogElement>(null);
  const playSurface = useRef<HTMLDivElement>(null);
  const auth = useAuthState();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const activeTab = searchParams.get("tab") === "leaderboard" ? "leaderboard" : "game";
  const tabItems = ["game", "leaderboard"].map(id => {
    const params = new URLSearchParams(searchParams);
    params.set("tab", id);
    return { id, label: id === "game" ? "Игра" : "Лидеры", to: `${location.pathname}?${params}` };
  });
  const [showGameOptions, setShowGameOptions] = useState(false);
  const [mode, setMode] = useState<GameMode>("timed");
  const [difficulty, setDifficulty] = useState<Difficulty>("easy");
  const [status, setStatus] = useState<GameStatus>("idle");
  const [activeTile, setActiveTile] = useState<number | null>(0);
  const [score, setScore] = useState(0);
  const [elapsedMs, setElapsedMs] = useState(0);
  const [remainingMs, setRemainingMs] = useState(TIMED_DURATION_MS);
  const [profile, setProfile] = useState<LeaderboardProfile>({
    display_name: "",
    participate: false,
    prompt_seen: false,
  });
  const [settingsName, setSettingsName] = useState("");
  const [settingsParticipate, setSettingsParticipate] = useState(false);
  const [showOnboarding, setShowOnboarding] = useState(false);
  const [isSavingSettings, setIsSavingSettings] = useState(false);
  const [settingsSaved, setSettingsSaved] = useState(false);
  const [settingsError, setSettingsError] = useState("");
  const [isEditingSettings, setIsEditingSettings] = useState(false);
  const [showConfirmSave, setShowConfirmSave] = useState(false);
  const [leaderboard, setLeaderboard] = useState<ReflexLeaderboardResponse>({ entries: [], me: null });
  const [leaderboardLoading, setLeaderboardLoading] = useState(true);
  const [leaderboardError, setLeaderboardError] = useState("");
  const meRowRef = useRef<HTMLDivElement | null>(null);

  const rafIdRef = useRef<number | null>(null);
  const startedAtRef = useRef<number | null>(null);
  const scoreRef = useRef(0);

  usePageScrollLock(status === "running");

  const boardSize = useMemo(
    () => DIFFICULTY_OPTIONS.find((item) => item.id === difficulty)?.size ?? 3,
    [difficulty]
  );
  const totalTiles = boardSize * boardSize;
  useGameLight(playSurface, ".reflex-tile.active", `${activeTab}:${boardSize}:${activeTile}`);

  const clearGameLoop = useCallback(() => {
    if (rafIdRef.current != null) {
      window.cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  }, []);

  const resetBoard = useCallback(() => {
    clearGameLoop();
    startedAtRef.current = null;
    scoreRef.current = 0;
    setStatus("idle");
    setScore(0);
    setElapsedMs(0);
    setRemainingMs(TIMED_DURATION_MS);
    setActiveTile(pickNextTile(totalTiles, null));
  }, [clearGameLoop, totalTiles]);

  useEffect(() => {
    resetBoard();
  }, [mode, difficulty, resetBoard]);

  useEffect(() => clearGameLoop, [clearGameLoop]);

  useEffect(() => {
    scoreRef.current = score;
  }, [score]);

  useEffect(() => {
    if (status !== "finished") return;
    const previousFocus = document.activeElement;
    const element = resultDialog.current;
    element?.showModal();
    return () => {
      element?.close();
      if (previousFocus instanceof HTMLElement && previousFocus.isConnected) previousFocus.focus();
    };
  }, [status]);

  const fetchLeaderboard = useCallback(async () => {
    try {
      setLeaderboardLoading(true);
      setLeaderboardError("");
      const data = await apiRequest<ReflexLeaderboardResponse>(
        "/api/reflex-grid-leaderboard",
        { mode, difficulty },
        "GET"
      );
      setLeaderboard(data);
    } catch (e) {
      setLeaderboardError(e instanceof Error ? e.message : "Не удалось загрузить таблицу лидеров");
    } finally {
      setLeaderboardLoading(false);
    }
  }, [difficulty, mode]);

  useEffect(() => {
    let cancelled = false;

    const load = async () => {
      try {
        const [profileData, leaderboardData] = await Promise.all([
          apiRequest<LeaderboardProfile>("/api/reaction-leaderboard/profile").catch(error => {
            if (error instanceof ApiError && error.status === 401) return { display_name: "", participate: false, prompt_seen: true };
            throw error;
          }),
          apiRequest<ReflexLeaderboardResponse>("/api/reflex-grid-leaderboard", { mode, difficulty }, "GET"),
        ]);
        if (cancelled) return;
        setProfile(profileData);
        setSettingsName(profileData.display_name || "");
        setSettingsParticipate(profileData.participate);
        setShowOnboarding(!profileData.prompt_seen);
        setLeaderboard(leaderboardData);
      } catch (e) {
        if (cancelled) return;
        setLeaderboardError(e instanceof Error ? e.message : "Не удалось загрузить данные игры");
      } finally {
        if (!cancelled) setLeaderboardLoading(false);
      }
    };

    void load();
    return () => {
      cancelled = true;
    };
  }, [mode, difficulty]);

  useEffect(() => {
    if (activeTab !== "leaderboard") return;
    if (!meRowRef.current) return;
    meRowRef.current.scrollIntoView({ block: "center", behavior: "smooth" });
  }, [activeTab, leaderboard]);

  const saveLeaderboardSettings = useCallback(
    async (options?: { fromOnboarding?: boolean }) => {
      const fromOnboarding = Boolean(options?.fromOnboarding);
      setIsSavingSettings(true);
      setSettingsSaved(false);
      setSettingsError("");
      try {
        const payload = {
          display_name: settingsName.trim(),
          participate: settingsParticipate,
          prompt_seen: true,
        };
        const data = await apiRequest<{ profile: LeaderboardProfile }>(
          "/api/reaction-leaderboard/profile",
          payload,
          "POST"
        );
        setProfile(data.profile);
        setSettingsName(data.profile.display_name);
        setSettingsParticipate(data.profile.participate);
        if (fromOnboarding) {
          setShowOnboarding(false);
        } else {
          setIsEditingSettings(false);
          setShowConfirmSave(false);
          setSettingsSaved(true);
          window.setTimeout(() => setSettingsSaved(false), 2200);
        }
        await fetchLeaderboard();
      } catch (e) {
        setSettingsError(e instanceof Error ? e.message : "Не удалось сохранить настройки");
      } finally {
        setIsSavingSettings(false);
      }
    },
    [fetchLeaderboard, settingsName, settingsParticipate]
  );

  const ticket = useRef<Promise<string | null> | null>(null);
  const submitResult = useCallback(
    async (nextScore: number, nextTimeMs: number) => {
      if (!profile.participate) return;
      const attempt = await ticket.current;
      if (!attempt) return;
      try {
        await apiRequest(
          "/api/reflex-grid-leaderboard/score",
          { attempt, mode, difficulty, score: nextScore, time_ms: Math.max(1, Math.round(nextTimeMs)) },
          "POST"
        );
        await fetchLeaderboard();
      } catch (e) {
        console.warn("Reflex grid leaderboard submit failed", e);
      }
    },
    [difficulty, fetchLeaderboard, mode, profile.participate]
  );

  const finishGame = useCallback(
    (finalScore: number, finalTimeMs: number) => {
      clearGameLoop();
      setStatus("finished");
      setElapsedMs(finalTimeMs);
      if (mode === "timed") {
        setRemainingMs(0);
      }
      void submitResult(finalScore, finalTimeMs);
    },
    [clearGameLoop, mode, submitResult]
  );

  const startLoop = useCallback(() => {
    playSurface.current?.scrollIntoView({ block: "start", behavior: "instant" });
    const tick = () => {
      if (startedAtRef.current == null) return;
      const now = performance.now();
      const elapsed = now - startedAtRef.current;
      setElapsedMs(elapsed);
      if (mode === "timed") {
        const left = Math.max(0, TIMED_DURATION_MS - elapsed);
        setRemainingMs(left);
        if (left <= 0) {
          finishGame(scoreRef.current, TIMED_DURATION_MS);
          return;
        }
      }
      rafIdRef.current = window.requestAnimationFrame(tick);
    };
    rafIdRef.current = window.requestAnimationFrame(tick);
  }, [finishGame, mode]);

  const startGame = useCallback(() => {
    if (activeTile == null) return;
    ticket.current = profile.participate
      ? apiRequest<{ attempt: string | null }>("/api/game-attempts", { variant: `${mode}:${difficulty}` }, "POST")
          .then(result => result.attempt).catch(() => null)
      : null;
    setStatus("running");
    setScore(1);
    scoreRef.current = 1;
    setElapsedMs(0);
    setRemainingMs(TIMED_DURATION_MS);
    startedAtRef.current = performance.now();
    setActiveTile(pickNextTile(totalTiles, activeTile));
    startLoop();
  }, [activeTile, startLoop, totalTiles, profile.participate, mode, difficulty]);

  const handleHit = useCallback(() => {
    if (status !== "running") return;
    const nextScore = scoreRef.current + 1;
    setScore(nextScore);
    scoreRef.current = nextScore;
    hapticImpact("light");
    setActiveTile((prev) => pickNextTile(totalTiles, prev));

    if (mode === "endless" && nextScore >= ENDLESS_TARGET) {
      const finalTime = startedAtRef.current == null ? elapsedMs : performance.now() - startedAtRef.current;
      finishGame(nextScore, finalTime);
    }
  }, [elapsedMs, finishGame, mode, status, totalTiles]);

  const handleTileClick = (index: number) => {
    if (index !== activeTile) return;
    if (status === "idle") {
      hapticImpact("medium");
      startGame();
      return;
    }
    if (status === "running") {
      handleHit();
    }
  };

  const settingsChanged =
    settingsName.trim() !== (profile.display_name || "").trim() || settingsParticipate !== profile.participate;

  const timerText = mode === "timed" ? formatRemaining(remainingMs) : `${formatSecondsMs(elapsedMs)}с`;

  const helperText =
    status === "running"
      ? "Жми только по подсвеченной плитке"
      : mode === "timed"
        ? "Тапни по подсвеченной плитке, потом за 10 секунд набери максимум"
        : "Тапни по подсвеченной плитке и закрой цель из 10 попаданий как можно быстрее";

  const myPlaceText = useMemo(() => {
    if (!leaderboard.me) return "Пока нет результата в таблице";
    if (mode === "timed") {
      return `Твое место: #${leaderboard.me.place} (${leaderboard.me.score} очков)`;
    }
    return `Твое место: #${leaderboard.me.place} (${formatSecondsMs(leaderboard.me.time_ms)} сек)`;
  }, [leaderboard.me, mode]);

  return (
    <div className="game-page reflex-game-page" onPointerMove={moveGameGlass} onPointerDown={moveGameGlass} onPointerLeave={leaveGameGlass} onPointerUp={leaveGameGlass} onPointerCancel={leaveGameGlass}>
      {showOnboarding && <GameLeaderboardPrompt
        name={settingsName} participate={settingsParticipate} saving={isSavingSettings} error={settingsError}
        onNameChange={setSettingsName} onParticipateChange={setSettingsParticipate}
        onContinue={() => { if (!isSavingSettings) void saveLeaderboardSettings({ fromOnboarding: true }); }}
        onDismiss={() => { setShowOnboarding(false); setSettingsError(""); setSettingsName(profile.display_name); setSettingsParticipate(profile.participate); }}
      />}

      {status === "finished" && createPortal(
        <dialog ref={resultDialog} className="reaction-modal-card reflex-finish-modal" aria-labelledby="reflex-result-title" onCancel={event => { event.preventDefault(); resetBoard(); }}>
            <h2 id="reflex-result-title" className="reaction-modal-title">{translatePage("Результат попытки")}</h2>
            <div className="reflex-finish-score">{score}</div>
            <div className="reflex-finish-label">{translatePage("попаданий")}</div>
            <p className="reaction-modal-text" style={{ marginTop: 10 }}>
              {mode === "timed"
                ? translatePage("За 10 секунд")
                : translatePage("За {{0}} секунд до цели {{1}}", [(formatSecondsMs(elapsedMs)), (ENDLESS_TARGET)])}
            </p>
            <button type="button" className="reaction-settings-save" onClick={resetBoard}>{translatePage("Сыграть снова")}</button>
            <Link className="game-result-exit" to={homeSectionPath("games")}>{translatePage("Выйти из игры")}</Link>
        </dialog>, document.body
      )}

      <GameExit playing={status === "running"} />
      <h1>Reflex Grid</h1>
      <p className="reaction-subtitle">{translatePage("Режимы: 10 секунд на максимум или 10 попаданий на время. Сложность меняет размер поля.")}</p>

      <GlassSwitch items={tabItems} selected={activeTab} label={translatePage("Игра и таблица лидеров")} className="game-view-switch" replace />

      <section className="reaction-slide">
        <div className="reaction-settings-card">
          <button
            type="button"
            className="reflex-options-toggle"
            aria-expanded={showGameOptions}
            onClick={() => setShowGameOptions((prev) => !prev)}
          >
            <span>{translatePage("Параметры игры: ")}{translatePage(MODE_OPTIONS.find((item) => item.id === mode)?.label)} •{" "}
              {translatePage(DIFFICULTY_OPTIONS.find((item) => item.id === difficulty)?.label)}
            </span>
            <span className={`reflex-options-chevron ${showGameOptions ? "open" : ""}`}>⌄</span>
          </button>

          {showGameOptions && (
            <>
              <div className="reflex-filter-grid">
                {MODE_OPTIONS.map((option) => (
                  <button
                    key={option.id}
                    type="button"
                    aria-pressed={mode === option.id}
                    className={`reflex-filter-btn ${mode === option.id ? "active" : ""}`}
                    onClick={() => {
                      hapticSelection();
                      setMode(option.id);
                    }}
                  >
                    {translatePage(option.label)}
                  </button>
                ))}
              </div>

              <div className="reflex-filter-grid reflex-filter-grid-difficulty">
                {DIFFICULTY_OPTIONS.map((option) => (
                  <button
                    key={option.id}
                    type="button"
                    aria-pressed={difficulty === option.id}
                    className={`reflex-filter-btn ${difficulty === option.id ? "active" : ""}`}
                    onClick={() => {
                      hapticSelection();
                      setDifficulty(option.id);
                    }}
                  >
                    {translatePage(option.label)}
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      </section>

      {activeTab === "game" && (
        <>
          <div ref={playSurface} className="reflex-play-surface game-play-surface" data-state={status}>
          <div className="reaction-timer-card reflex-timer-card" data-state={status}>
            <div className="reaction-main-time">{mode === "timed" ? timerText : formatSecondsMs(elapsedMs)}</div>
            <div className="reaction-time-unit">{status === "idle" ? translatePage("Попытка ещё не началась") : mode === "timed" ? translatePage("Осталось секунд") : translatePage("Прошло секунд")}</div>
            <div className="reaction-result">{mode === "timed" ? translatePage("Попаданий: {{0}}", [(score)]) : translatePage("Попаданий: {{0}} / {{1}}", [(score), (ENDLESS_TARGET)])}</div>
          </div>

          <p className="reaction-helper" role="status">{translatePage(helperText)}</p>
          <div
            className="reflex-grid"
            data-size={boardSize}
            style={{ gridTemplateColumns: `repeat(${boardSize}, minmax(0, 1fr))` }}
          >
            {Array.from({ length: totalTiles }).map((_, index) => (
              <button
                key={`${difficulty}-${index}`}
                type="button"
                className={`reflex-tile ${index === activeTile ? "active" : ""}`}
                data-analytics-action={status === 'idle' && index === activeTile ? 'game_start' : 'game_hit'} onClick={() => handleTileClick(index)}
                aria-label={translatePage("Плитка {{0}}", [(index + 1)])}
                aria-pressed={index === activeTile}
              />
            ))}
          </div>

          <button type="button" className="reaction-settings-edit reflex-reset-button" onClick={resetBoard}>
            {status === 'running' ? translatePage("Сбросить попытку") : translatePage("Подготовить новое поле")}
          </button>
          </div>

          <section className="reaction-slide">
            <div className="reaction-settings-card">
              <div className="reaction-settings-title">{translatePage("Общий профиль лидерборда")}</div>
              {!auth.signedIn ? <p className="reaction-settings-caption"><Link to="/account">{translatePage("Войдите")}</Link>{translatePage(", чтобы настроить имя и участие в рейтинге.")}</p> : !isEditingSettings ? (
                <>
                  <p className="reaction-settings-caption">{translatePage("Сейчас: ")}{profile.participate ? translatePage("участвуешь") : translatePage("не участвуешь")} {profile.display_name ? `• ${profile.display_name}` : ""}
                  </p>
                  <button
                    type="button"
                    className="reaction-settings-edit"
                    onClick={() => {
                      setSettingsName(profile.display_name || "");
                      setSettingsParticipate(profile.participate);
                      setIsEditingSettings(true);
                      setShowConfirmSave(false);
                      setSettingsError("");
                    }}
                  >{translatePage("Изменить настройки")}</button>
                </>
              ) : (
                <>
                  <input
                    className="reaction-input"
                    aria-label={translatePage("Имя в таблице")} name="display_name" autoComplete="nickname"
                    placeholder={translatePage("Имя в таблице")}
                    value={settingsName}
                    onChange={(e) => setSettingsName(e.target.value)}
                    maxLength={32}
                  />
                  <div className="reaction-toggle-row">
                    <button
                      type="button"
                      aria-pressed={settingsParticipate}
                      className={`reaction-toggle-btn ${settingsParticipate ? "active" : ""}`}
                      onClick={() => setSettingsParticipate(true)}
                    >{translatePage("Да")}</button>
                    <button
                      type="button"
                      aria-pressed={!settingsParticipate}
                      className={`reaction-toggle-btn ${!settingsParticipate ? "active" : ""}`}
                      onClick={() => setSettingsParticipate(false)}
                    >{translatePage("Нет")}</button>
                  </div>
                  {!showConfirmSave ? (
                    <div className="reaction-settings-actions">
                      <button
                        type="button"
                        className="reaction-settings-cancel"
                        onClick={() => {
                          setIsEditingSettings(false);
                          setShowConfirmSave(false);
                          setSettingsError("");
                        }}
                      >{translatePage("Отмена")}</button>
                      <button type="button" className="reaction-settings-save" disabled={!settingsChanged} onClick={() => setShowConfirmSave(true)}>{translatePage("Продолжить")}</button>
                    </div>
                  ) : (
                    <div className="reaction-confirm-box">
                      <div className="reaction-confirm-text">{translatePage("Подтвердить сохранение новых настроек участия?")}</div>
                      <div className="reaction-settings-actions">
                        <button type="button" className="reaction-settings-cancel" onClick={() => setShowConfirmSave(false)}>{translatePage("Назад")}</button>
                        <button
                          type="button"
                          className="reaction-settings-save"
                          disabled={isSavingSettings}
                          onClick={() => {
                            void saveLeaderboardSettings();
                          }}
                        >
                          {isSavingSettings ? translatePage("Сохраняем…") : translatePage("Подтвердить")}
                        </button>
                      </div>
                    </div>
                  )}
                </>
              )}
              {settingsSaved && <div role="status" className="reaction-settings-status">{translatePage("Настройки сохранены")}</div>}
              {settingsError && <div role="alert" className="reaction-settings-error">{settingsError}</div>}
            </div>
          </section>
        </>
      )}

      {activeTab === "leaderboard" && (
        <section className="reaction-slide">
          <div className="reaction-leaderboard-card">
            <div className="reaction-leaderboard-header">
              <div className="reaction-leaderboard-title">{translatePage("Таблица лидеров")}</div>
              <div className="reaction-my-place">{myPlaceText}</div>
            </div>
            {leaderboardLoading ? (
              <div className="reaction-leaderboard-empty">{translatePage("Загрузка…")}</div>
            ) : leaderboardError ? (
              <div role="alert" className="reaction-leaderboard-empty">{leaderboardError}<button type="button" className="reaction-settings-edit" onClick={() => void fetchLeaderboard()}>{translatePage("Повторить загрузку")}</button></div>
            ) : leaderboard.entries.length === 0 ? (
              <div className="reaction-leaderboard-empty">{translatePage("Пока нет результатов для этой комбинации режима и сложности.")}</div>
            ) : (
              <div className="reaction-leaderboard-list">
                {leaderboard.entries.map((entry) => (
                  <div
                    key={`${entry.player_id}-${entry.mode}-${entry.difficulty}-${entry.score}-${entry.time_ms}`}
                    ref={entry.is_me ? meRowRef : null}
                    className={`reaction-row ${entry.is_me ? "is-me" : ""} ${entry.place <= 3 ? `top-${entry.place}` : ""}`}
                  >
                    <div className="reaction-row-place">
                      #{entry.place}
                    </div>
                    <div className="reaction-row-name-wrap">
                      <div className="reaction-row-name">{entry.name}</div>
                    </div>
                    <div className="reaction-row-time">
                      {mode === "timed" ? translatePage("{{0}} очк", [(entry.score)]) : translatePage("{{0}}с", [(formatSecondsMs(entry.time_ms))])}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </section>
      )}
    </div>
  );
}

export default ReflexGridGamePage;
