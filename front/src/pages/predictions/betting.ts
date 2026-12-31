export type Wager = { choice: string; odds: number; stake: number };
export type Bets = Record<string, Wager>;
export type Tickets = Record<
  string,
  Wager & { status: 'pending' | 'won' | 'lost' | 'refund'; name?: string; locked: number; paid: number }
>;
export type Betting = {
  active: boolean;
  balance: number;
  version: number;
  minimum: number;
  maximum: number;
  per_round: number;
  saved: Tickets;
  prices: Record<string, Record<string, number>>;
  markets: string[];
  participants: { id: string; name: string; odds: number }[];
};
export const marketNames: Record<string, string> = {
  sprint_pole_driver: 'Спринт-поул',
  sprint_winner_driver: 'Спринт-победа',
  winner_driver: 'Победитель',
  second_driver: '2 место',
  third_driver: '3 место',
  fourth_driver: '4 место',
  fifth_driver: '5 место',
  pole_driver: 'Поул-позиция',
  fastest_lap_driver: 'Лучший круг',
  first_retirement_driver: 'Первый сход',
  safety_car: 'Машина безопасности',
  contest: 'Победитель конкурса',
};
export const oddsText = (value: number, locale: string) =>
  '×' + (value / 100).toLocaleString(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const payout = (b: Wager) => Math.floor((b.stake * b.odds) / 100);
export const sum = (bets: Bets, calc: (b: Wager) => number = (b) => b.stake) =>
  Object.values(bets).reduce((a, b) => a + calc(b), 0);
export const limit = (book: Betting, bets: Bets) =>
  Math.min(book.balance, book.per_round - sum(book.saved)) - sum(bets);
export function usableBets(book: Betting | null | undefined, bets: Bets, sprint: boolean): Bets {
  if (!book?.active) return {};
  const valid: Bets = {};
  for (const [field, bet] of Object.entries(bets)) {
    if (book.saved[field] || (field.startsWith('sprint_') && !sprint)) continue;
    if (field === 'contest') {
      const player = book.participants.find((p) => p.id === bet.choice);
      if (player) valid[field] = { ...bet, odds: player.odds };
    } else if (book.prices[field]?.[bet.choice] === bet.odds) {
      valid[field] = bet;
    }
  }
  return valid;
}
