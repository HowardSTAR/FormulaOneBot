import { useEffect, useState } from "react";
import { apiRequest, ApiError, invalidateApiReads, readCookie } from "./api";
import { SingleFlight } from './singleFlight';

export function hasTelegramAuth(): boolean {
  const tg = (window as unknown as { Telegram?: { WebApp?: { initData?: string } } }).Telegram?.WebApp;
  const initData = tg?.initData ?? "";
  return Boolean(initData && initData.trim().length > 0);
}

export type WebsiteUser = {
  id: number;
  email: string | null;
  telegram_id: number | null;
  email_verified: boolean;
  role: "user" | "admin" | "superadmin";
  display_name: string | null;
  telegram_username: string | null;
};

export const AUTH_CHANGED_EVENT = "turbotears-auth-changed";
const pendingUser = new SingleFlight();
let identityVersion = 0;
let snapshot: { key: string; user: WebsiteUser | null; expires: number } | undefined;

export function getWebsiteUser(): Promise<WebsiteUser | null> {
  return pendingUser.run(String(identityVersion), async () => {
    try {
      return await getWebsiteUserStrict();
    } catch {
      return null;
    }
  });
}

/** A failed request is not the same as a signed-out visitor. */
export function getWebsiteUserStrict(): Promise<WebsiteUser | null> {
  const version = identityVersion;
  const key = `${version}:${readCookie('turbotears_csrf') ?? ''}`;
  if (snapshot?.key === key && snapshot.expires > Date.now()) return Promise.resolve(snapshot.user);
  return pendingUser.run(`strict:${key}`, async () => {
    let user: WebsiteUser | null;
    try { user = await apiRequest<WebsiteUser>('/api/auth/me'); }
    catch (error) { if (!(error instanceof ApiError && error.status === 401)) throw error; user = null; }
    if (version === identityVersion) snapshot = { key, user, expires: Date.now() + 2000 };
    return user;
  });
}

const authChannel = typeof window !== "undefined" && "BroadcastChannel" in window
  ? new BroadcastChannel(AUTH_CHANGED_EVENT) : null;
authChannel?.addEventListener("message", invalidateIdentity);

export function notifyAuthChanged(): void {
  invalidateIdentity();
  authChannel?.postMessage(null);
}

function invalidateIdentity(): void {
  snapshot = undefined;
  identityVersion += 1;
  pendingUser.clear();
  invalidateApiReads();
  window.dispatchEvent(new Event(AUTH_CHANGED_EVENT));
}

export type AuthState = {
  userId?: number;
  loaded: boolean;
  signedIn: boolean;
  personalized: boolean;
  telegramMiniApp: boolean;
  role: WebsiteUser["role"] | null;
};

export function useAuthState(): AuthState {
  const telegramMiniApp = hasTelegramAuth();
  const [state, setState] = useState<AuthState>(() => ({
    loaded: telegramMiniApp,
    signedIn: telegramMiniApp,
    personalized: telegramMiniApp,
    telegramMiniApp,
    role: null,
  }));

  useEffect(() => {
    let active = true;
    let generation = 0;
    const refresh = () => {
      const current = ++generation;
      const identity = identityVersion;
      const update = (value: AuthState) => {
        if (active && current === generation && identity === identityVersion) setState(value);
      };
      if (telegramMiniApp) {
        void apiRequest<{ role: "admin" | "superadmin" }>("/api/admin/me")
          .then(({ role }) => update({ loaded: true, signedIn: true, personalized: true, telegramMiniApp: true, role }))
          .catch(() => update({ loaded: true, signedIn: true, personalized: true, telegramMiniApp: true, role: null }));
      } else {
        void getWebsiteUserStrict().then(user => update({
          loaded: true, userId: user?.id, signedIn: Boolean(user), personalized: Boolean(user?.telegram_id),
          telegramMiniApp: false, role: user?.role ?? null,
        })).catch(() => {
          // A timeout or server outage must not clear an established identity.
          if (active && current === generation && identity === identityVersion) {
            setState(previous => ({ ...previous, loaded: true }));
          }
        });
      }
    };
    refresh();
    window.addEventListener(AUTH_CHANGED_EVENT, refresh);
    return () => { active = false; window.removeEventListener(AUTH_CHANGED_EVENT, refresh); };
  }, [telegramMiniApp]);

  return state;
}
