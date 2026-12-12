import { useEffect, useState } from 'react';
import { apiRequest } from './api';
import { visibleInterval } from './visibleInterval';

type Years = { current: number; latest: number };

export function useSeasonYears() {
  const [years, setYears] = useState<Years | null>(null);
  useEffect(() => {
    let active = true;
    const refresh = async () => {
      try {
        const data = await apiRequest<Years>('/api/seasons');
        if (!Number.isInteger(data.current) || !Number.isInteger(data.latest) || data.latest < data.current) throw new Error();
        if (active) setYears(data);
      } catch {
        const current = new Date().getUTCFullYear();
        if (active) setYears(previous => previous ?? { current, latest: current });
      }
    };
    void refresh();
    const stop = visibleInterval(() => void refresh(), 3600000);
    return () => { active = false; stop(); };
  }, []);
  return years;
}
