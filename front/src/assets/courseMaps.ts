import atlas from './circuitAtlas.json';
import { detailedCircuits, type DetailedCircuit } from './detailedCircuits';
import { resolveCircuitAsset } from './circuitAsset';

export const courses = new Map(Object.entries(detailedCircuits));
for (const [event, raw] of Object.entries(atlas)) {
  const { zones, timing, corners, finish, apex, ...base } = raw;
  const [detection, activation] = timing[0];
  courses.set(event, {
    ...base,
    revision: 'FIA · ' + raw.season,
    detectionDescription: '',
    activationDescription: '',
    sectorDescription: '',
    timing: timing as DetailedCircuit['timing'],
    apex: apex as DetailedCircuit['apex'],
    detection: detection as [number, number],
    activation: activation as [number, number],
    corners: corners as DetailedCircuit['corners'],
    finish: finish as [number, number],
    zones: zones.map((path, i) => ({
      name: (raw.zoneType === 'DRS' ? 'DRS ' : 'SM A') + (i + 1),
      path,
      description: '',
    })),
  });
}

// Keep the published reference year. An archive must never masquerade as current instructions.
export function mapForEvent(event: string, season: number, location?: string) {
  const name = resolveCircuitAsset(event, location, season);
  const map = courses.get(name);
  if (!map || map.season > season) return null;
  if (name === 'Spanish Grand Prix' && /barcelona|montmel|catalu/i.test(location ?? '')) return null;
  return map;
}

export function outlineSvg(event: string) {
  const data = courses.get(event);
  if (!data) throw new Error('Missing circuit');
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${data.viewBox}"><path fill="none" stroke="#fff" stroke-width="16" d="${data.sectors.join(' ').replaceAll(' M', ' L')}"/></svg>`;
}
