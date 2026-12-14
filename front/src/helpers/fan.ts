import { useEffect, useState } from 'react';
import { apiRequest } from './api';
import { AUTH_CHANGED_EVENT } from './auth';
import type { Avatar } from '../pages/profile/avatar';

export type Fan = {
  personal?: { theme?: string; livery?: string };
  id: number;
  season: number;
  first: boolean;
  step: number;
  name: string;
  nickname: string;
  username?: string;
  avatar: Avatar;
  team: string | null;
  drivers: string[];
  experience: string | null;
  team_colors: boolean;
  colors: boolean;
  publish_results: boolean;
};
export async function saveFan(values: Record<string, unknown>) {
  const data = await apiRequest<Fan>('/api/hub/fan', values, 'PATCH');
  window.dispatchEvent(new CustomEvent('tt-fan', { detail: data }));
  return data;
}
export function useFan(active: boolean) {
  const [fan, set] = useState<Fan>();
  useEffect(() => {
    if (!active) {
      set(undefined);
      return;
    }
    let version = 0;
    const read = () => {
      const token = ++version;
      set(undefined);
      void apiRequest<Fan>('/api/hub/fan')
        .then((data) => {
          if (token === version) set(data);
        })
        .catch(() => {});
    };
    const change = (e: Event) => {
      version++;
      set((e as CustomEvent<Fan>).detail);
    };
    const equip = (e: Event) => {
      const personal = (e as CustomEvent<Fan['personal']>).detail;
      set((current) => (current ? { ...current, personal } : current));
    };
    read();
    window.addEventListener('tt-equipment', equip);
    window.addEventListener('tt-fan', change);
    window.addEventListener(AUTH_CHANGED_EVENT, read);
    return () => {
      version++;
      window.removeEventListener('tt-equipment', equip);
      window.removeEventListener('tt-fan', change);
      window.removeEventListener(AUTH_CHANGED_EVENT, read);
    };
  }, [active]);
  return fan;
}
export function seedFan(fan: Fan) {
  try {
    const raw = sessionStorage.getItem('fan-' + fan.id);
    if (raw) {
      const saved: Fan = JSON.parse(raw);
      if (saved.id === fan.id && saved.season === fan.season && fan.first)
        return { ...saved, step: fan.step };
    }
  } catch {
    /* optional */
  }
  const tg = (
    window as unknown as {
      Telegram?: { WebApp?: { initDataUnsafe?: { user?: { first_name: string; username?: string } } } };
    }
  ).Telegram?.WebApp?.initDataUnsafe?.user;
  return {
    ...fan,
    name: fan.name || tg?.first_name?.slice(0, 32) || '',
    nickname: fan.nickname || fan.username || tg?.username || '',
  };
}
