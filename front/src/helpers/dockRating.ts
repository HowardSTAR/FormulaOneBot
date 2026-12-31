export type DockRace = { round: number; event_name: string; date?: string; race_start_utc?: string; is_cancelled?: boolean; is_testing?: boolean; is_postponed?: boolean; race_status?: string; race_end_utc?: string };
/** Published results end the estimated window. Explicit live and delay flags take priority over time. */
export function raceReadyForVoting(race: DockRace, now: number) {
  if (race.is_testing || race.is_cancelled || race.is_postponed) return false;
  const status = race.race_status?.trim().toLowerCase();
  if (status && ['cancelled', 'canceled', 'abandoned', 'delayed', 'postponed', 'live', 'running',
    'in_progress', 'suspended', 'red_flag'].includes(status)) return false;
  const start = Date.parse(race.race_start_utc ?? '');
  if (!(start <= now)) return false;
  if (status && ['results_ready', 'completed', 'finished'].includes(status)) return true;
  const end = Date.parse(race.race_end_utc ?? '');
  return now >= (end > start ? end : start + 3 * 3600000);
}

export function latestDockRace(races: DockRace[], now: number): DockRace | undefined {
  const started = (race: DockRace) => race.race_start_utc && /(Z|[+-]\d\d:\d\d)$/i.test(race.race_start_utc)
    ? Date.parse(race.race_start_utc) : NaN;
  const eligible = (race: DockRace) => Number.isFinite(started(race))
    ? raceReadyForVoting(race, now)
    : !race.is_cancelled && !race.is_testing && !race.is_postponed && !race.race_status
      && /^\d{4}-\d{2}-\d{2}$/.test(race.date || '') && Date.parse(`${race.date}T00:00:00Z`) + 86400000 <= now;
  const order = (race: DockRace) => Number.isFinite(started(race)) ? started(race) : Date.parse(race.date!);
  return races.filter(race => Number.isInteger(race.round) && race.round > 0 && race.round <= 30 && eligible(race))
    .sort((a, b) => order(b) - order(a))[0];
}
