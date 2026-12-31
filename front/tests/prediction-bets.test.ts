import test from 'node:test';
import assert from 'node:assert/strict';
import {
  type Betting,
  type Bets,
  limit,
  oddsText,
  payout,
  sum,
  usableBets,
} from '../src/pages/predictions/betting.ts';

const book: Betting = {
  balance: 74,
  active: true,
  version: 1,
  minimum: 1,
  maximum: 100,
  per_round: 100,
  saved: { pole_driver: { choice: 'NOR', odds: 208, stake: 30, locked: 1, status: 'pending', paid: 0 } },
  markets: ['winner_driver', 'contest', 'pole_driver', 'sprint_pole_driver'],
  prices: { winner_driver: { NOR: 205 }, pole_driver: { NOR: 208 }, sprint_pole_driver: { LEC: 272 } },
  participants: [{ id: '100', name: 'Test', odds: 342 }],
};
const bets: Bets = {
  winner_driver: { choice: 'NOR', odds: 205, stake: 40 },
  contest: { choice: '100', odds: 230, stake: 5 },
  sprint_pole_driver: { choice: 'LEC', odds: 272, stake: 5 },
};
test('Round exposure includes accepted bets and the wallet already reflects their debit', () => {
  assert.equal(limit(book, bets), 20);
  assert.equal(limit({ ...book, balance: 60 }, bets), 10);
  assert.equal(sum(bets, payout), 82 + 11 + 13);
  assert.equal(oddsText(205, 'ru-RU'), '×2,05');
});
test('Restoring a shared draft respects closed sprint, price changes and accepted picks', () => {
  const restored = usableBets(book, { ...bets, pole_driver: book.saved.pole_driver }, false);
  assert.deepEqual(restored, { winner_driver: bets.winner_driver, contest: { ...bets.contest, odds: 342 } });
  assert.equal(bets.contest.odds, 230);
  assert.deepEqual(usableBets({ ...book, active: false }, bets, true), {});
  assert.deepEqual(usableBets({ ...book, prices: {}, participants: [] }, bets, true), {});
  assert.equal(usableBets(book, bets, true).sprint_pole_driver.stake, 5);
});
