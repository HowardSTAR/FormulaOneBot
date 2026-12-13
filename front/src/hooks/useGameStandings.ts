import { useCallback, useEffect, useState } from "react";
import { apiRequest } from "../helpers/api";

export type GameSeason = { season: number; seasons: number[]; current_season: number };

export function useGameStandings<T extends { entries: unknown[]; me: unknown }>(
  endpoint: string, initial: T, mode?: string, difficulty?: string,
) {
  const [season, setSeason] = useState<number>();
  const [leaderboard, setBoard] = useState<T & Partial<GameSeason>>(initial);
  const [leaderboardLoading, setLoading] = useState(true);
  const [leaderboardError, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const fetchLeaderboard = useCallback(() => setRevision(value => value + 1), []);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      setError("");
      try {
        const board = await apiRequest<T & GameSeason>(endpoint, { season, mode, difficulty });
        if (!cancelled) setBoard(board);
      } catch (error) {
        if (!cancelled) setError(error instanceof Error ? error.message : "Не удалось загрузить таблицу лидеров");
      } finally {
        if (!cancelled) setLoading(false);
      }
    }
    void load();
    return () => { cancelled = true; };
  }, [endpoint, season, mode, difficulty, revision]);

  return { leaderboard, leaderboardLoading, leaderboardError, fetchLeaderboard, season, setSeason };
}
