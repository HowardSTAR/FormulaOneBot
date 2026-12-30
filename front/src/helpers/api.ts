import { SingleFlight } from './singleFlight';
import { dataReceiptKey } from './dataReceipt';
import { apiErrorMessage } from './errorMessages';

// Точно как в web/app/static/js/common.js — читаем при каждом запросе
function getInitData(): string {
  const tg = typeof window !== 'undefined'
    ? (window as unknown as { Telegram?: { WebApp?: { initData?: string } } }).Telegram?.WebApp
    : undefined;
  return tg?.initData ?? '';
}

export function readCookie(name: string): string | null {
  if (typeof document === 'undefined') return null;
  const prefix = `${encodeURIComponent(name)}=`;
  const item = document.cookie.split('; ').find((value) => value.startsWith(prefix));
  return item ? decodeURIComponent(item.slice(prefix.length)) : null;
}

// VITE_API_URL = полный URL бэкенда, если фронт и API на разных серверах
// BASE_URL = базовый путь, если приложение развёрнуто в подпапке (например /bot/)
const CONFIGURED_API_BASE = (import.meta.env.VITE_API_URL as string) || '';
const IS_LOCAL_HOST = typeof window !== 'undefined'
  && ['localhost', '127.0.0.1'].includes(window.location.hostname);
const API_BASE = IS_LOCAL_HOST ? '' : CONFIGURED_API_BASE;
const PATH_BASE = ((import.meta.env.BASE_URL as string) || '/').replace(/\/$/, '');
const REQUEST_TIMEOUT_MS = Number(import.meta.env.VITE_API_TIMEOUT_MS || 15000);
const reportedErrors = new Map<string,number>();
const pendingReads = new SingleFlight();

// Shared by events and API diagnostics. Re-check long-lived tabs and installed PWAs.
let policy: { until: number; enabled: Promise<boolean> } | undefined;
export function analyticsAvailable(): Promise<boolean> {
  const now = Date.now();
  if (!policy || policy.until <= now) {
    const enabled = apiRequest<{ enabled: boolean }>('/api/analytics/config', {}, 'GET', 4000)
      .then(data => data.enabled === true).catch(() => false);
    policy = { until: now + 60000, enabled };
  }
  return policy.enabled;
}

export async function analyticsEnabled() {
  return readCookie('f1hub_stats') === 'v1-yes' && await analyticsAvailable();
}

export function invalidateApiReads(): void {
  pendingReads.clear();
}

function apiUrl(endpoint: string): URL {
  const path = (PATH_BASE + endpoint).replace(/\/+/g, '/');
  return API_BASE ? new URL(endpoint, API_BASE) : new URL(path, window.location.origin);
}

export function apiAssetUrl(
  endpoint: string,
  params: Record<string, string | number | boolean | undefined> = {}
): string {
  const url = apiUrl(endpoint);
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== '') {
      url.searchParams.set(key, String(value));
    }
  });
  return url.toString();
}

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) { super(message); this.name = 'ApiError'; this.status = status; }
  toString(): string { return this.message; }
}

export function apiRequest<T = unknown>(
  endpoint: string,
  params: Record<string, unknown> = {},
  method: 'GET' | 'POST' | 'PATCH' | 'DELETE' = 'GET',
  timeoutMs: number = REQUEST_TIMEOUT_MS,
): Promise<T> {
  const request = () => executeApiRequest<T>(endpoint, params, method, timeoutMs);
  if (method !== 'GET') return request();
  const key = JSON.stringify([
    endpoint, Object.entries(params).sort(([a], [b]) => a.localeCompare(b)),
    getInitData(), readCookie('turbotears_csrf'), timeoutMs,
  ]);
  return pendingReads.run(key, request);
}

export async function fetchBody(url: string | URL, init: RequestInit, timeout = REQUEST_TIMEOUT_MS) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  const timer = window.setTimeout(abort, timeout);
  if (init.signal?.aborted) abort();
  else init.signal?.addEventListener('abort', abort, { once: true });
  try {
    const response = await fetch(url, { ...init, signal: controller.signal });
    return { response, body: await response.text() };
  } finally {
    window.clearTimeout(timer);
    init.signal?.removeEventListener('abort', abort);
  }
}

async function executeApiRequest<T = unknown>(
  endpoint: string,
  params: Record<string, unknown> = {},
  method: 'GET' | 'POST' | 'PATCH' | 'DELETE' = 'GET',
  timeoutMs: number = REQUEST_TIMEOUT_MS
): Promise<T> {
  const requestedRoute = dataReceiptKey(window.location.pathname, window.location.search);
  const url = apiUrl(endpoint);

  const headers: HeadersInit = {
    'Content-Type': 'application/json',
  };
  const initData = getInitData();
  if (initData) {
    headers['X-Telegram-Init-Data'] = initData;
  }
  const csrf = readCookie('turbotears_csrf');
  if (csrf) {
    headers['X-CSRF-Token'] = csrf;
  }

  const options: RequestInit = { method, headers, credentials: 'include' };
  if (endpoint.startsWith('/api/analytics/')) {
    options.cache = 'no-store';
    options.keepalive = method === 'POST';
  }
  if (/^\/api\/(seasons?|next-race|weekend-schedule|race-details|predictions\/(window|current|preview))$/.test(endpoint)) {
    options.cache = 'no-store';
  }

  if (method === 'GET') {
    Object.keys(params).forEach((key) => {
      const val = params[key];
      if (val !== null && val !== undefined) {
        url.searchParams.append(key, String(val));
      }
    });
  } else if (method !== 'DELETE' || Object.keys(params).length > 0) {
    options.body = JSON.stringify(params);
  }

  if (import.meta.env.DEV) {
    console.log(`[API] ${method} ${url.toString()}`);
  }

  let response: Response;
  let body: string;
  const reportError = (error_code: number) => {
    if (endpoint.startsWith('/api/analytics/')) return;
    const path = window.location.pathname.startsWith('/share/') ? '/share' : window.location.pathname;
    if (!/^\/[a-zA-Z0-9/_-]*$/.test(path) || path.length > 160) return;
    if (Date.now() - (reportedErrors.get(path) || 0) < 300000) return;
    reportedErrors.set(path,Date.now());
    const platform = getInitData() ? 'telegram' : window.matchMedia('(display-mode: standalone)').matches || (navigator as Navigator & { standalone?: boolean }).standalone ? 'pwa' : 'browser';
    // No response body, URL query, form values, or stack trace. Raw fetch avoids recursion.
    void analyticsEnabled().then(enabled => {
      if (enabled) return fetch(apiAssetUrl('/api/analytics/event'), { method:'POST',credentials:'include',headers,
        body:JSON.stringify({event:'error',path,platform,error_code}),keepalive:true });
    }).catch(() => {});
  };
  try {
    ({ response, body } = await fetchBody(url, options, timeoutMs));
  } catch (e) {
    reportError(0);
    if ((e as Error)?.name === 'AbortError') {
      throw new ApiError('Превышено время ожидания ответа сервера.', 0);
    }
    throw new ApiError('Нет соединения с сервером. Проверьте сеть и повторите запрос.', 0);

  }

  const contentType = response.headers.get('content-type') || '';
  if (response.status >= 500) reportError(response.status);
  if (contentType.includes('text/html')) {
    throw new ApiError('Сервис временно недоступен. Попробуйте повторить запрос.', response.status);
  }

  if (!response.ok) {
    if (response.status === 401 && getInitData() && !endpoint.startsWith('/api/auth/')) {
      throw new ApiError('Сеанс Telegram истёк. Закройте приложение и откройте его снова из бота.', 401);
    }
    let payload: unknown;
    try {
      payload = JSON.parse(body);
    } catch { /* response without JSON */ }
    throw new ApiError(apiErrorMessage(payload, response.status), response.status);
  }

  try {
    if (response.status === 204) return undefined as T;
    const payload = JSON.parse(body) as T;
    if (method === 'POST' && /^\/api\/(reaction-leaderboard|reflex-grid-leaderboard|race-game-leaderboard)\/score$/.test(endpoint)
      && (payload as { saved?: boolean })?.saved === true) {
      window.dispatchEvent(new Event('turbotears:trophy-check'));
    }
    // UI receipt only, no source-freshness claim or extra network traffic.
    if (method === 'GET' && !/^\/api\/(?:auth|account|admin|analytics|settings|favorites)(?:\/|$)/.test(endpoint)
      && endpoint !== '/api/web-notifications/unread-count') {
      window.dispatchEvent(new CustomEvent('f1hub:data-received', {detail: {route: requestedRoute, at: Date.now()}}));
    }
    return payload;
  } catch {
    throw new ApiError('Не удалось прочитать ответ сервера. Попробуйте повторить запрос.', response.status);
  }
}
