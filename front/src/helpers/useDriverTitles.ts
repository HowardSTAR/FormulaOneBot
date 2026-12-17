import { useEffect, useState } from 'react';
import { useChampionshipTitle } from './useChampionshipTitle';
import { apiRequest } from './api';

export type Champion = { driverId: string; name: string; code: string; years: number[] };
export type TitleIndex = Record<string, Champion>;

export function useDriverTitles() {
  const year = new Date().getFullYear();
  const [current, setCurrent] = useState<{ round: number; drivers: (Omit<Champion, 'years'> & { points: number })[] }>();
  const isChampion = useChampionshipTitle(year, current?.round ?? null, 'drivers');
  const winner = current?.drivers?.find(driver => isChampion(driver.code, driver.points));
  const [archive, setTitles] = useState<TitleIndex>({});
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    apiRequest<{ champions: Champion[] }>('/api/driver-champions', {}, 'GET', 45000)
      .then(({ champions }) => {
        if (active) setTitles(Object.fromEntries(champions.map(item => [item.driverId, item])));
      })
      .catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [attempt]);
  useEffect(() => {
    let active = true;
    apiRequest<NonNullable<typeof current>>('/api/drivers', { season: year })
      .then(data => { if (active) setCurrent(data); })
      .catch(() => { /* Completed championships are independent of live standings. */ });
    return () => { active = false; };
  }, [year]);
  const titles = winner?.driverId && Object.keys(archive).length ? {
    ...archive,
    [winner.driverId]: { ...winner, years: [...(archive[winner.driverId]?.years ?? []), year] },
  } : archive;
  return { titles, failed, retry: () => { setFailed(false); setAttempt(value => value + 1); } };
}
