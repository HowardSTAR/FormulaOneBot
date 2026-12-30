import { apiRequest } from './api';

export async function accountSubscription() {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return null;
  const reg = await navigator.serviceWorker.getRegistration('/');
  const sub = await reg?.pushManager.getSubscription();
  if (!sub) return null;
  const { subscribed } = await apiRequest<{ subscribed: boolean }>(
    '/api/web-notifications/subscription/status', { endpoint: sub.endpoint }, 'POST',
  );
  return subscribed ? sub : null;
}

export async function disconnectDevice(sub: PushSubscription) {
  await apiRequest('/api/web-notifications/subscription', { endpoint: sub.endpoint }, 'DELETE', 4000);
  await sub.unsubscribe();
}
