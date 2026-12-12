import { analyticsEnabled, apiRequest, readCookie } from './api';
import { hasTelegramAuth } from './auth';
import { deviceType, platform, screenContext } from './analyticsContext';
import { pageTitles } from './pageTitles';

let queue = Promise.resolve();
function send(body: Record<string, unknown>) {
  if (readCookie('f1hub_stats') !== 'v1-yes') return;
  // Serialize the first POST and subsequent actions so they share one visitor cookie.
  queue = queue.then(async () => {
    if (!await analyticsEnabled()) return;
    await apiRequest('/api/analytics/event', {
      ...body, event_id: crypto.randomUUID(), platform: analyticsPlatform(),
      device_type: deviceType(navigator.userAgent, navigator.maxTouchPoints),
    }, 'POST', 5000);
  }).catch(() => {});
}

export function analyticsPlatform() {
  const standalone = window.matchMedia('(display-mode: standalone)').matches
    || Boolean((navigator as Navigator & { standalone?: boolean }).standalone);
  return platform(hasTelegramAuth(), standalone);
}

export function trackPrediction(event: 'prediction_view' | 'prediction_start', season: number, round: number) {
  send({ event, path: '/predictions', season, round });
}

const actions = new Set(['schedule_open','predictions_open','calendar_open','session_open','results_open','compare_open','history_open','wiki_open',
  'prediction_submit','game_start','game_restart','settings_save','favorites_toggle','vote_submit','review_open',
  'filter_change','tab_change','back','expand','button','navigate','screen','game_hit']);
const recent = new Map<string, number>();
export function analyticsPath(path: string): string | null {
  if (path.startsWith('/share/')) return '/share';
  return pageTitles[path] && !['/admin','/prediction-analytics','/reset-password'].includes(path) ? path : null;
}
export function trackAction(action: string, path = window.location.pathname, destination = '') {
  const safePath = analyticsPath(path);
  if (!safePath || !actions.has(action)) return;
  const key = `${safePath}:${action}:${destination}`;
  const now = Date.now();
  if (now - (recent.get(key) || 0) < 700) return;
  recent.set(key, now);
  if (recent.size > 100) recent.delete(recent.keys().next().value!);
  send({event: 'click', action, path: safePath, destination: analyticsPath(destination) || ''});
}

export function trackScreen(path: string, action = 'screen') {
  const safePath = analyticsPath(path);
  if (!safePath) return;
  send({event: 'screen_view', action, path: safePath});
}

export function trackHomeEvent(event: 'guide_opened' | 'guide_closed' | 'schedule_opened') {
  send({event, path: '/'});
}

/** Only stable action codes and public route names. Never collect text, values or query strings. */
export function observeActions() {
  const click = (event: MouseEvent) => {
    const target = event.target instanceof Element ? event.target.closest('button,a,summary,[data-analytics-action]') : null;
    if (!target || target.closest('.analytics-choice') || target.matches(':disabled,[aria-disabled="true"]')) return;
    let destination = '';
    let navigation = 'navigate';
    if (target instanceof HTMLAnchorElement) {
      const url = new URL(target.href, window.location.origin);
      if (url.origin === window.location.origin) {
        destination = analyticsPath(url.pathname) || '';
        const { action } = screenContext(destination, url.search);
        if (action !== 'screen') navigation = action;
      }
    }
    const action = target.getAttribute('data-analytics-action') || (target.tagName === 'SUMMARY' ? 'expand'
      : destination ? navigation : target.closest('.segmented-tabs,.predictions-tabs,.voting-tabs') ? 'tab_change' : 'button');
    trackAction(action, window.location.pathname, destination);
  };
  const change = (event: Event) => {
    if (event.target instanceof HTMLSelectElement) trackAction('filter_change');
  };
  document.addEventListener('click', click, {capture: true});
  document.addEventListener('change', change, {capture: true});
  return () => { document.removeEventListener('click', click, {capture: true}); document.removeEventListener('change', change, {capture: true}); };
}
