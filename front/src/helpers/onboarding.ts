export const ONBOARDING_KEY = 'turbotears-onboarding-v2';
export const ONBOARDING_CHANGED = 'turbotears-onboarding-changed';
export const ONBOARDING_START = 'turbotears-onboarding-start';
export const startOnboarding = () => window.dispatchEvent(new Event(ONBOARDING_START));
export const interests = {
  weekend: { route: '/season', label: 'Расписание и результаты' },
  predictions: { route: '/predictions', label: 'Прогнозы и лиги' },
  guide: { route: '/wiki', label: 'Правила и термины' },
} as const;
export type Interest = keyof typeof interests;
export const notificationTopics = [
  { bit: 1, label: 'Итоги гонки' },
  { bit: 16, label: 'Итоги других сессий' },
  { bit: 2, label: 'Прогнозы' },
  { bit: 4, label: 'Голосования' },
  { bit: 8, label: 'Игры и заезды' },
] as const;
export const notificationChannels = [
  { value: 'telegram', label: 'В Telegram' },
  { value: 'web', label: 'Push на устройстве' },
  { value: 'inbox', label: 'Только история на сайте' },
] as const;
export type Channel = typeof notificationChannels[number]['value'];
export type CompanionPreferences = {
  companion_interest: Interest | 'skipped' | null;
  notification_channel: Channel | null;
  notification_topics: number;
  reminder_sessions: number;
  notifications_enabled: boolean;
  telegram_linked: boolean;
};
type OnboardingState = { status: 'completed' | 'skipped'; interest?: Interest };
let sessionState: OnboardingState | null = null;

export function readOnboarding(): OnboardingState | null {
  try {
    const value = JSON.parse(localStorage.getItem(ONBOARDING_KEY) || 'null');
    if (value && ['completed', 'skipped'].includes(value.status)) return { status: value.status, interest: Object.hasOwn(interests, value.interest) ? value.interest : undefined };
  } catch { /* Storage may be unavailable in an embedded or private browser. */ }
  return sessionState;
}

export function saveOnboarding(status: OnboardingState['status'], interest?: Interest) {
  sessionState = { status, interest };
  try { localStorage.setItem(ONBOARDING_KEY, JSON.stringify(sessionState)); } catch { /* Keep the choice for this session. */ }
}
