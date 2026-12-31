import { useAuthState } from '../helpers/auth';
import { visibleInterval } from '../helpers/visibleInterval';
import { useEffect, useState, useCallback, useRef, type ReactNode } from "react";
import { apiRequest } from "../helpers/api";
import { HeroDataContext } from "./heroDataContextObject";
import { getDisplayTimezone } from '../helpers/timezone';

export type NextRaceStatus = "ok" | "season_finished" | "error";

export type SessionItem = {
  name: string;
  utc_iso?: string;
  utc?: string;
};

export type NextRaceResponse = {
  status?: NextRaceStatus;
  event_name?: string;
  is_cancelled?: boolean;
  country?: string;
  location?: string;
  season?: number;
  standings_season?: number;
  round?: number;
  date?: string;
  fmt_date?: string;
  local?: string;
  race_start_utc?: string;
  next_session_iso?: string;
  next_session_name?: string;
};

type ScheduleResponse = { sessions?: SessionItem[] };

type HeroDataState = {
  nextRace: NextRaceResponse | null;
  schedule: SessionItem[];
  userTz: string;
  loaded: boolean;
};

export type HeroDataContextValue = HeroDataState & {
  load: () => Promise<void>;
  setUserTimezone: (value: string) => void;
};

const initialState: HeroDataState = {
  nextRace: null,
  schedule: [],
  userTz: getDisplayTimezone(),
  loaded: false,
};

export function HeroDataProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<HeroDataState>(initialState);
  const { signedIn, loaded: identityLoaded, userId } = useAuthState();
  const setUserTimezone = useCallback((value: string) => {
    try { new Intl.DateTimeFormat('en', { timeZone: value }); } catch { return; }
    setState(previous => ({ ...previous, userTz: value }));
  }, []);
  useEffect(() => {
    if (!identityLoaded) return;
    if (!signedIn) { setUserTimezone(getDisplayTimezone()); return; }
    let active = true;
    void apiRequest<{ timezone?: string }>('/api/account/settings').then(settings => {
      if (active && settings.timezone) setUserTimezone(settings.timezone);
    }).catch(() => { /* Keep device time when settings are unavailable. */ });
    return () => { active = false; };
  }, [identityLoaded, signedIn, userId, setUserTimezone]);
  const pending = useRef<Promise<void> | null>(null);

  const load = useCallback(() => {
    if (pending.current) return pending.current;
    const request = (async () => {
      try {
        const raceData = await apiRequest<NextRaceResponse>("/api/next-race");
        let schedule: SessionItem[] = [];

        if (raceData.status === "ok" && raceData.season && raceData.round) {
          try {
            const scheduleData = await apiRequest<ScheduleResponse>("/api/weekend-schedule", {
              season: raceData.season,
              round_number: raceData.round,
            });
            if (scheduleData?.sessions?.length) {
              schedule = scheduleData.sessions;
            }
          } catch {
            // Fallback to next_session_iso/next_session_name from next-race
          }
        }
        setState(prev => ({ ...prev, nextRace: raceData, schedule, loaded: true }));
      } catch (e) {
        console.error(e);
        setState((prev) => prev.nextRace?.status === "ok" ? prev : ({
          ...prev,
          nextRace: { status: "error", event_name: e instanceof Error ? e.message : "Ошибка" },
          loaded: true,
        }));
      }
    })().finally(() => { pending.current = null; });
    pending.current = request;
    return request;
  }, []);

  useEffect(() => {
    if (state.loaded) return visibleInterval(() => void load(), 300000);
  }, [state.loaded, load]);

  return (
    <HeroDataContext.Provider value={{ ...state, load, setUserTimezone }}>
      {children}
    </HeroDataContext.Provider>
  );
}
