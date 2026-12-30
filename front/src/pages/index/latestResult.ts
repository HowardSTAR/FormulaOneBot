import type { SessionResultKind } from '../../helpers/sessionClassification';

export type LatestResult = {
  season: number; round: number | null; session: SessionResultKind | null;
  practice?: number; top?: string[]; race_name?: string;
};

export function resultLink(result: LatestResult | null, season: number) {
  if (!result?.round || !result.session) return `/season?year=${season}&filter=past`;
  const params = new URLSearchParams({ season: String(result.season), round: String(result.round) });
  if (result.session === 'practice') params.set('session', String(result.practice || 1));
  return `/${result.session}-results?${params}`;
}
