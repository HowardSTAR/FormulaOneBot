export type Policy = {
  shop?: boolean;
  places: number[];
  version: number;
  early: number;
  onboarding: number;
  game: number;
  daily_limit: number;
  weekly_limit: number;
  streak: number;
  rounds: number;
  achievement: number;
  daily: number;
  event: number;
};
export type Award = { amount: number; place?: number; first?: string; rules: Policy };
export const reasons: Record<string, string> = {
  bet: 'Ставка', bet_win: 'Выигрыш', bet_adjustment: 'Пересчёт ставки', bet_refund: 'Возврат ставки',
  gp: 'Гран-при',
  early: 'Быстрый старт',
  game: 'Игра',
  achievement: 'Достижение',
  onboarding: 'Знакомство',
  streak: 'Серия прогнозов',
  purchase: 'Покупка',
  correction: 'Корректировка',
  event: 'Событие',
  daily: 'Задание',
};
export type Ledger = {
  balance: number;
  debt: number;
  more: boolean;
  rules: Policy;
  shop: boolean;
  history: { id: number; created: number; kind: string; reference: string; amount: number; balance: number }[];
};
