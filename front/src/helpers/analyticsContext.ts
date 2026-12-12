// User agent and touch capabilities stay on the device. Only a coarse class is sent.
export function deviceType(userAgent: string, touchPoints: number) {
  if (/iPad|Tablet|PlayBook|Silk\//i.test(userAgent)
      || (/Macintosh/i.test(userAgent) && touchPoints > 1)
      || (/Android/i.test(userAgent) && !/Mobile/i.test(userAgent))) return 'tablet';
  if (/Mobile|Android|iPhone|iPod|Windows Phone/i.test(userAgent)) return 'mobile';
  return /Windows|Macintosh|Linux|CrOS/i.test(userAgent) ? 'desktop' : 'unknown';
}

export function platform(telegram: boolean, standalone: boolean) {
  return telegram ? 'telegram' : standalone ? 'pwa' : 'browser';
}

const sessions = new Set(['race', 'quali', 'sprint', 'sprint-quali', 'fp1', 'fp2', 'fp3']);

export function screenContext(path: string, search: string) {
  const params = new URLSearchParams(search);
  const weekend = path === '/next-race' || path === '/race-details';
  const session = params.get('session') || '';
  const tab = weekend && sessions.has(session) ? session : '';
  const results = path.endsWith('-results') || (weekend && (tab || params.get('results') === '1'))
    || (path === '/season' && params.get('filter') === 'past');
  const action = results ? 'results_open' : path === '/predictions' ? 'predictions_open'
    : weekend || path === '/season' ? 'schedule_open' : 'screen';
  // This local identity suppresses effect replays and unrelated query changes.
  return { action, key: [path, action, tab].join(':') };
}
