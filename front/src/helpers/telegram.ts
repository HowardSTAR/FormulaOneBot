type HapticAPI = {
  selectionChanged?: () => void;
  impactOccurred?: (style: "light" | "medium" | "heavy" | "rigid" | "soft") => void;
  notificationOccurred?: (type: "error" | "success" | "warning") => void;
};

type TelegramWebApp = {
  openLink?: (url: string) => void;
  initData?: string;
  platform?: string;
  HapticFeedback?: HapticAPI;
  ready?: () => void;
  expand?: () => void;
  isFullscreen?: boolean;
  requestFullscreen?: () => void;
  exitFullscreen?: () => void;
  isVersionAtLeast?: (version: string) => boolean;
  isVerticalSwipesEnabled?: boolean;
  disableVerticalSwipes?: () => void;
  enableVerticalSwipes?: () => void;
  BackButton?: { show(): void; hide(): void; onClick(callback: () => void): void; offClick(callback: () => void): void };
  setHeaderColor?: (color: string) => void;
  setBackgroundColor?: (color: string) => void;
};

/** Must be called synchronously from the user's click. Otherwise use the anchor. */
export function openExternalLink(url: string): boolean {
  const tg = getTelegramWebApp();
  if (!tg?.initData || !tg.openLink || !/^https?:\/\//.test(url)) return false;
  try { tg.openLink(url); return true; } catch { return false; }
}

function getTelegramWebApp(): TelegramWebApp | undefined {
  return (window as unknown as { Telegram?: { WebApp?: TelegramWebApp } }).Telegram?.WebApp;
}

/** Protect game gestures in the host window, including gestures inside its iframe. */
export function suspendTelegramVerticalSwipes(): () => void {
  const tg = getTelegramWebApp();
  if (!tg?.initData || !tg.isVersionAtLeast?.("7.7")
    || !tg.disableVerticalSwipes || !tg.enableVerticalSwipes) {
    return () => {};
  }
  const wasEnabled = tg.isVerticalSwipesEnabled !== false;
  try {
    tg.disableVerticalSwipes();
  } catch (e) {
    console.warn("Telegram swipe setup error", e);
    return () => {};
  }
  return () => {
    if (!wasEnabled) return;
    try {
      tg.enableVerticalSwipes?.();
    } catch (e) {
      console.warn("Telegram swipe restore error", e);
    }
  };
}

function getHaptic(): HapticAPI | undefined {
  const telegram = getTelegramWebApp();
  // telegram-web-app.js exposes a compatibility object in regular browsers too.
  // initData is the reliable signal that the page is actually inside Telegram.
  return telegram?.initData ? telegram.HapticFeedback : undefined;
}

/** Лёгкая вибрация при смене выбора (тумблер, переключатель) */
export function hapticSelection(): void {
  getHaptic()?.selectionChanged?.();
}

/** Тактильная отдача при нажатии кнопки */
export function hapticImpact(style: "light" | "medium" | "heavy" = "medium"): void {
  getHaptic()?.impactOccurred?.(style);
}

export function initTelegram(): boolean {
  const tg = getTelegramWebApp();
  if (!tg?.initData) {
    return false;
  }
  try {
    tg.ready?.();
    tg.expand?.();
    const bgColor = document.documentElement.dataset.theme === 'dark' ? '#141518' : '#f5f5f7';
    tg.setHeaderColor?.(bgColor);
    tg.setBackgroundColor?.(bgColor);
  } catch (e) {
    console.warn("Telegram WebApp init error", e);
  }
  const mobile = ["ios", "android", "android_x"].includes(tg.platform ?? "");
  if (mobile) document.documentElement.dataset.telegramMobile = "true";
  try {
    if (tg.isVersionAtLeast?.("8.0")) {
      if (mobile && !tg.isFullscreen) {
        tg.requestFullscreen?.();
      } else if (!mobile && tg.isFullscreen) {
        // Also handle links/configuration that explicitly launch in fullscreen.
        tg.exitFullscreen?.();
      }
    }
  } catch (e) {
    console.warn("Telegram fullscreen setup error", e);
  }
  return true;
}

export function bindTelegramBack(show: boolean, back: () => void) {
  const app = getTelegramWebApp();
  const button = app?.BackButton;
  if (!app?.initData || !button || !app.isVersionAtLeast?.('6.1')) return;
  if (!show) { button.hide(); return; }
  button.onClick(back);
  button.show();
  return () => { button.offClick(back); button.hide(); };
}
