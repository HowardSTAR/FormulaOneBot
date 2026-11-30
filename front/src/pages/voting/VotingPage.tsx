import { useLanguage as usePageLanguage } from '../../helpers/language';
import { useState, useEffect, useCallback, useRef, useSyncExternalStore } from "react";
import { useSearchParams } from "react-router-dom";
import { BackButton } from "../../components/BackButton";
import { DriverPicker, type PickerDriver } from "../../components/DriverPicker";
import { apiRequest } from "../../helpers/api";
import { Chart, type ChartConfiguration, registerables } from "chart.js";
import { hapticSelection } from "../../helpers/telegram";
import { getTheme, subscribeTheme } from "../../helpers/theme";
import { PageFeedback } from '../../components/PageFeedback';
import { RaceRating } from './RaceRating';
import "./voting.css";

Chart.register(...registerables);

const currentRealYear = new Date().getFullYear();

type Race = { round: number; event_name: string; location: string; date: string; race_start_utc?: string };
type DriverOption = PickerDriver;
type SeasonResponse = { races?: Race[] };
type DriversResponse = { drivers?: DriverOption[] };
type VotesResponse = { race_votes: Record<number, number>; driver_votes: Record<number, string> };
type StatsResponse = { stats: { round: number; avg: number; count: number }[] };
type DriverStatsResponse = { stats: { driver_code: string; count: number }[] };

function ChartIcon() {
  return (
    <svg className="voting-title-icon" viewBox="0 0 24 24" aria-hidden="true">
      <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />
    </svg>
  );
}

function VotingPage() {
  const { t: translatePage } = usePageLanguage();
  const [searchParams] = useSearchParams();
  const linkedSeason = Number(searchParams.get("season"));
  const linkedRound = Number(searchParams.get("round"));
  const targetRound = Number.isInteger(linkedRound) && linkedRound > 0 && linkedRound <= 30 ? linkedRound : null;
  const [tab, setTab] = useState<"race" | "driver">("race");
  const year = Number.isInteger(linkedSeason) && linkedSeason >= 1950 && linkedSeason <= currentRealYear
    ? linkedSeason : currentRealYear;
  const [races, setRaces] = useState<Race[]>([]);
  const [drivers, setDrivers] = useState<DriverOption[]>([]);
  const [raceVotes, setRaceVotes] = useState<Record<number, number>>({});
  const [driverVotes, setDriverVotes] = useState<Record<number, string>>({});
  const [stats, setStats] = useState<StatsResponse["stats"]>([]);
  const [driverStats, setDriverStats] = useState<DriverStatsResponse["stats"]>([]);
  const [expandedRound, setExpandedRound] = useState<number | null>(targetRound);
  const scrolledTarget = useRef<string | null>(null);
  const [chartExpanded, setChartExpanded] = useState(false);
  const theme = useSyncExternalStore(subscribeTheme, getTheme, getTheme);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [voteError, setVoteError] = useState('');
  const loadSequence = useRef(0);
  const [saving, setSaving] = useState<number | null>(null);
  const chartRaceRef = useRef<HTMLCanvasElement>(null);
  const chartDriverRef = useRef<HTMLCanvasElement>(null);
  const chartRaceInstanceRef = useRef<Chart | null>(null);
  const chartDriverInstanceRef = useRef<Chart | null>(null);

  const now = new Date();
  const finishedRaces = races.filter((r) => {
    if (r.race_start_utc) {
      const raceStart = new Date(r.race_start_utc);
      const raceEnd = new Date(raceStart.getTime() + 60 * 60 * 1000);
      return now > raceEnd;
    }
    const dayStart = new Date(now);
    dayStart.setHours(0, 0, 0, 0);
    const raceEnd = new Date(r.date);
    raceEnd.setDate(raceEnd.getDate() + 1);
    return raceEnd < dayStart;
  });

  const loadData = useCallback(async (season: number) => {
    const sequence = ++loadSequence.current;
    setLoading(true);
    setError('');
    try {
      const [seasonRes, votesRes, statsRes, driverStatsRes, driversRes] = await Promise.all([
        apiRequest<SeasonResponse>("/api/season", { season }),
        apiRequest<VotesResponse>("/api/votes/me", { season }),
        apiRequest<StatsResponse>("/api/votes/stats", { season }),
        apiRequest<DriverStatsResponse>("/api/votes/driver-stats", { season }),
        apiRequest<DriversResponse>("/api/drivers", { season }),
      ]);
      if (sequence !== loadSequence.current) return;
      setRaces(seasonRes.races || []);
      const completed = (seasonRes.races || []).filter(r => r.date && Date.parse(r.race_start_utc || r.date) < Date.now() - 3 * 3600000);
      setExpandedRound(targetRound || (completed.length ? Math.max(...completed.map(r => r.round)) : null));
      setRaceVotes(votesRes.race_votes || {});
      setDriverVotes(votesRes.driver_votes || {});
      setStats(statsRes.stats || []);
      setDriverStats(driverStatsRes.stats || []);
      setDrivers(driversRes.drivers || []);
    } catch (e) {
      if (sequence === loadSequence.current) setError(e instanceof Error ? e.message : 'Не удалось загрузить голосование');
    } finally {
      if (sequence === loadSequence.current) setLoading(false);
    }
  }, [targetRound]);

  const cancelPendingLoad = useCallback(() => { loadSequence.current++; }, []);
  useEffect(() => {
    void loadData(year);
    return cancelPendingLoad;
  }, [year, loadData, cancelPendingLoad]);

  useEffect(() => {
    if (loading || !targetRound) return;
    const key = `${year}-${targetRound}`;
    if (scrolledTarget.current === key) return;
    const item = document.getElementById(`voting-round-${targetRound}`);
    if (!item) return;
    item.scrollIntoView({ block: "center", behavior: "instant" });
    scrolledTarget.current = key;
  }, [loading, races, targetRound, year]);

  // График гонок: линия с точками (средняя оценка по этапам)
  useEffect(() => {
    const el = chartRaceRef.current;
    if (!el || tab !== "race") return;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    const colors = getComputedStyle(el);
    const grid = colors.getPropertyValue("--design-line").trim();
    const ink = colors.getPropertyValue("--design-muted").trim();

    chartRaceInstanceRef.current?.destroy();
    chartRaceInstanceRef.current = null;

    const statsMap = Object.fromEntries(stats.filter(s => s.count > 0 && Number.isFinite(s.avg)).map((s) => [s.round, s.avg]));
    const labels = finishedRaces.map((r) => `R${r.round}`);
    const data = finishedRaces.map((r) => statsMap[r.round] ?? null);

    const config: ChartConfiguration<"line"> = {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: translatePage("Средняя оценка"),
            data,
            borderColor: "#e10600",
            backgroundColor: "rgba(225, 6, 0, 0.1)",
            fill: true,
            pointRadius: 5,
            pointHoverRadius: 8,
            tension: 0.3,
            borderWidth: 2,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: { padding: { top: 24, right: 24, bottom: 24, left: 24 } },
        plugins: { legend: { display: false } },
        scales: {
          x: {
            grid: { color: grid },
            ticks: { color: ink, padding: 8 },
          },
          y: {
            min: 0,
            max: 5,
            grid: { color: grid },
            ticks: { color: ink, padding: 8, precision: 0 },
          },
        },
      },
    };
    chartRaceInstanceRef.current = new Chart(ctx, config);
    return () => chartRaceInstanceRef.current?.destroy();
  }, [stats, finishedRaces, tab, chartExpanded, theme, translatePage]);

  // График пилотов: столбцы (голоса за пилота дня)
  useEffect(() => {
    const el = chartDriverRef.current;
    if (!el || tab !== "driver") return;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    const colors = getComputedStyle(el);
    const grid = colors.getPropertyValue("--design-line").trim();
    const ink = colors.getPropertyValue("--design-muted").trim();

    chartDriverInstanceRef.current?.destroy();
    chartDriverInstanceRef.current = null;

    const labels = driverStats.map((s) => s.driver_code);
    const data = driverStats.map((s) => s.count);

    const config: ChartConfiguration<"bar"> = {
      type: "bar",
      data: {
        labels,
        datasets: [
          {
            label: translatePage("Голоса «Пилот дня» за сезон"),
            data,
            backgroundColor: "rgba(225, 6, 0, 0.6)",
            borderColor: "#e10600",
            borderWidth: 1,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: { padding: { top: 20, right: 24, bottom: 20, left: 24 } },
        plugins: { legend: { display: false } },
        scales: {
          x: {
            grid: { display: false },
            ticks: { color: ink, maxRotation: 45 },
          },
          y: {
            min: 0,
            suggestedMax: (data.length ? Math.max(...data, 1) : 1) * 1.15,
            grid: { color: grid },
            ticks: { color: ink, padding: 8, precision: 0 },
          },
        },
      },
    };
    chartDriverInstanceRef.current = new Chart(ctx, config);
    return () => chartDriverInstanceRef.current?.destroy();
  }, [driverStats, tab, chartExpanded, theme, translatePage]);

  const handleRaceVote = async (round: number, rating: number) => {
    hapticSelection();
    setSaving(round);
    setVoteError('');
    try {
      await apiRequest("/api/votes/race", { season: year, round, rating }, "POST");
      setRaceVotes((prev) => ({ ...prev, [round]: rating }));
      const [statsRes] = await Promise.all([
        apiRequest<StatsResponse>("/api/votes/stats", { season: year }),
      ]);
      setStats(statsRes.stats || []);
    } catch (e) {
      setVoteError(e instanceof Error ? e.message : 'Не удалось сохранить оценку');
    } finally {
      setSaving(null);
    }
  };

  const handleDriverVote = async (round: number, driverCode: string) => {
    hapticSelection();
    setSaving(round);
    setVoteError('');
    try {
      await apiRequest("/api/votes/driver", { season: year, round, driver_code: driverCode }, "POST");
      setDriverVotes((prev) => ({ ...prev, [round]: driverCode }));
      const [driverStatsRes] = await Promise.all([
        apiRequest<DriverStatsResponse>("/api/votes/driver-stats", { season: year }),
      ]);
      setDriverStats(driverStatsRes.stats || []);
    } catch (e) {
      setVoteError(e instanceof Error ? e.message : 'Не удалось сохранить голос');
    } finally {
      setSaving(null);
    }
  };

  const toggleAccordion = (round: number) => {
    hapticSelection();
    setExpandedRound((prev) => (prev === round ? null : round));
  };

  return (
    <>
      <BackButton>{translatePage("← Главное меню")}</BackButton>
      <div className="voting-page-header">
        <div className="voting-page-heading">
          <h1>{translatePage("Голосование")}</h1>
          <div className="voting-season-title">{translatePage("СЕЗОН ")}{year}</div>
        </div>

        <div className="segmented-tabs voting-page-tabs">
          <div
            className="segmented-slider"
            style={{ transform: tab === "race" ? "translateX(0)" : "translateX(100%)" }}
            aria-hidden
          />
          <button
            type="button"
            className={`segmented-tab ${tab === "race" ? "active" : ""}`}
            aria-pressed={tab === "race"}
            onClick={() => {
              hapticSelection();
              setTab("race");
            }}
          >{translatePage("Гонка")}</button>
          <button
            type="button"
            className={`segmented-tab ${tab === "driver" ? "active" : ""}`}
            aria-pressed={tab === "driver"}
            onClick={() => {
              hapticSelection();
              setTab("driver");
            }}
          >{translatePage("Пилот дня")}</button>
        </div>
      </div>

      {loading && <div className="loading full-width"><div className="spinner" /><div>{translatePage("Загрузка голосования...")}</div></div>}
      {error && <PageFeedback message={translatePage(error)} retry={() => void loadData(year)} />}
      {voteError && <p role="alert" className="ui-warning">{voteError}</p>}

      {!loading && !error && (
        <div className="voting-page-shell">
          {/* График — скрыт по умолчанию, раскрывается по клику */}
          {tab === "race" && (
            <div className="voting-chart-accordion">
              <button
                type="button"
                className={`voting-chart-toggle ${chartExpanded ? "expanded" : ""}`}
                aria-expanded={chartExpanded}
                onClick={() => {
                  hapticSelection();
                  setChartExpanded((v) => !v);
                }}
              >
                <span className="voting-chart-title"><ChartIcon />{translatePage("Средняя оценка гонок по этапам")}</span>
                <span className="voting-accordion-chevron" aria-hidden="true">{chartExpanded ? "▼" : "▶"}</span>
              </button>
              <div className={`voting-chart-body ${chartExpanded ? "expanded" : ""}`}>
                <div className="voting-accordion-inner">
                  {chartExpanded && (
                    <div className="voting-chart">
                      <canvas ref={chartRaceRef} role="img" aria-label={translatePage("Средние оценки гонок сообщества. Точные значения и ваши оценки — в таблице ниже.")} />
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}
          {tab === "driver" && (
            <div className="voting-chart-accordion">
              <button
                type="button"
                className={`voting-chart-toggle ${chartExpanded ? "expanded" : ""}`}
                aria-expanded={chartExpanded}
                onClick={() => {
                  hapticSelection();
                  setChartExpanded((v) => !v);
                }}
              >
                <span className="voting-chart-title"><ChartIcon />{translatePage("Голоса «Пилот дня» за сезон")}</span>
                <span className="voting-accordion-chevron" aria-hidden="true">{chartExpanded ? "▼" : "▶"}</span>
              </button>
              <div className={`voting-chart-body ${chartExpanded ? "expanded" : ""}`}>
                <div className="voting-accordion-inner">
                  {chartExpanded && (
                    <div className="voting-chart">
                      <canvas ref={chartDriverRef} role="img" aria-label={translatePage("Количество голосов за пилотов дня. Точные значения — в таблице ниже.")} />
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}

          <div className="voting-accordion-list">
            <details><summary>{translatePage("Точные оценки и голоса")}</summary><div className="ui-table-scroll">
              {tab === 'race' ? <table><caption>{translatePage("Оценки гонок: ваши и сообщества")}</caption><thead><tr><th>{translatePage("Этап")}</th><th>{translatePage("Ваша оценка")}</th><th>{translatePage("Средняя")}</th><th>{translatePage("Оценок")}</th></tr></thead><tbody>{finishedRaces.map(race => {
                const summary = stats.find(item => item.round === race.round);
                return <tr key={race.round}><th scope="row">{race.event_name}</th><td>{raceVotes[race.round] ?? translatePage("Не оценена")}</td><td>{summary?.count ? summary.avg.toFixed(1) : translatePage("Нет оценок")}</td><td>{summary?.count ?? 0}</td></tr>;
              })}</tbody></table> : <table><caption>{translatePage("Голоса за пилота дня")}</caption><thead><tr><th>{translatePage("Пилот")}</th><th>{translatePage("Голосов")}</th></tr></thead><tbody>{driverStats.map(item => <tr key={item.driver_code}><th scope="row">{drivers.find(driver => driver.code === item.driver_code)?.name || item.driver_code}</th><td>{item.count}</td></tr>)}</tbody></table>}
            </div></details>
            {[...finishedRaces].sort((a,b) => b.round-a.round).map((race) => {
              const isExpanded = expandedRound === race.round;
              const myRaceVote = raceVotes[race.round];
              const myDriverVote = driverVotes[race.round];
              const isSaving = saving === race.round;
              // Same Moscow calendar deadline as the API and notification worker.
              const driverVotingEnds = new Date(
                Date.parse(race.date.slice(0, 10) + "T00:00:00+03:00") + 3 * 86400000,
              );
              const driverVotingClosed = now >= driverVotingEnds;

              return (
                <div key={race.round} id={`voting-round-${race.round}`} className="voting-accordion-item">
                  <button
                    type="button"
                    className={`voting-accordion-header ${isExpanded ? "expanded" : ""}`}
                    aria-expanded={isExpanded}
                    aria-controls={`voting-panel-${race.round}`}
                    onClick={() => toggleAccordion(race.round)}
                  >
                    <span className="voting-accordion-title">
                      R{race.round} — {race.event_name}
                    </span>
                    <span className="voting-accordion-badge">
                      {tab === "race"
                        ? myRaceVote
                          ? translatePage("Ваша оценка: {{0}}/5", [(myRaceVote)])
                          : translatePage("Вы не оценили")
                        : myDriverVote
                          ? myDriverVote
                          : "—"}
                    </span>
                    <span className="voting-accordion-chevron" aria-hidden="true">{isExpanded ? "▼" : "▶"}</span>
                  </button>
                  <div id={`voting-panel-${race.round}`} className="voting-accordion-body" hidden={!isExpanded}>
                    <div className="voting-accordion-inner">
                      {tab === 'race' && <p className="ui-data-context">{stats.find(item => item.round === race.round)?.count ? translatePage("Сообщество: {{0}}/5 · оценок: {{1}}", [(stats.find(item => item.round === race.round)!.avg.toFixed(1)), (stats.find(item => item.round === race.round)!.count)]) : translatePage("Сообщество пока не оценило гонку")}</p>}
                      {tab === "race" && (
                        <RaceRating value={myRaceVote} saving={isSaving}
                          onChange={rating => { void handleRaceVote(race.round, rating); }} />
                      )}
                      {tab === "driver" && (
                        <div className="voting-drivers">
                          {driverVotingClosed && (
                            <div className="voting-closed-msg">{translatePage("Голосование закрыто (00:00 МСК, третий день после гонки)")}</div>
                          )}
                          {!driverVotingClosed && <DriverPicker label={translatePage("Пилот дня")} season={year} drivers={drivers}
                            value={myDriverVote || ""} disabled={isSaving}
                            onChange={code => { void handleDriverVote(race.round, code); }} />}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>

          {finishedRaces.length === 0 && !loading && (
            <p className="voting-empty">{translatePage("Пока нет завершённых гонок для голосования")}</p>
          )}
        </div>
      )}
    </>
  );
}

export default VotingPage;
