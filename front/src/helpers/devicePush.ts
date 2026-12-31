import { apiRequest } from './api';

type Registration = { subscribed: boolean; needs_refresh?: boolean; delivery_error?: boolean };

function applicationKey(sub: PushSubscription) {
  const key = sub.options?.applicationServerKey;
  if (!key) return undefined;
  return btoa(String.fromCharCode(...new Uint8Array(key))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

export async function deviceStatus(sub?: PushSubscription) {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return null;
  if (!sub) {
    const reg = await navigator.serviceWorker.getRegistration('/');
    sub = await reg?.pushManager.getSubscription() ?? undefined;
  }
  if (!sub) return null;
  const status = await apiRequest<Registration>(
    '/api/web-notifications/subscription/status',
    { endpoint: sub.endpoint, application_server_key: applicationKey(sub) }, 'POST',
  );
  return status.subscribed ? { ...status, sub } : null;
}

// Account logout must also disconnect registrations that can no longer receive push.
export async function accountSubscription() {
  return (await deviceStatus())?.sub ?? null;
}

export async function disconnectDevice(sub: PushSubscription) {
  await apiRequest('/api/web-notifications/subscription', { endpoint: sub.endpoint }, 'DELETE', 4000);
  await sub.unsubscribe();
}

export async function connectDevice(publicKey: string, switchToWeb: boolean, confirmReplace: () => boolean) {
  const value = atob(publicKey.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4-publicKey.length%4)%4));
  const applicationServerKey = Uint8Array.from(value, char => char.charCodeAt(0));
  const reg = await navigator.serviceWorker.ready;
  const existing = await reg.pushManager.getSubscription();
  let sub = existing;
  if (existing) {
    const current = await deviceStatus(existing);
    if (!current) {
      if (!confirmReplace()) return null;
      await existing.unsubscribe();
      sub = null;
    } else if (current.needs_refresh || current.delivery_error) {
      await disconnectDevice(existing);
      sub = null;
    }
  }
  sub ??= await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey });
  try {
    const { p256dh, auth } = sub.toJSON().keys!;
    await apiRequest('/api/web-notifications/subscription', {
      endpoint: sub.endpoint, p256dh, auth, application_server_key: applicationKey(sub) ?? publicKey,
      switch_to_web: switchToWeb,
    }, 'POST');
  } catch (error) {
    if (sub !== existing) await sub.unsubscribe();
    throw error;
  }
  return sub;
}
