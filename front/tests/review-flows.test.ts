import test from 'node:test';
import assert from 'node:assert/strict';
import { mergeInbox } from '../src/helpers/inboxPages.ts';
import { finishTime } from '../src/helpers/sessionClassification.ts';
import { resultLink } from '../src/pages/index/latestResult.ts';

test('polling preserves the history cursor and replaces edited events by ID', () => {
  const prior = { items: [{ id: 4, title: 'old' }, { id: 3, title: 'prior' }], next_before: 3 };
  const page = { items: [{ id: 5, title: 'new' }, { id: 4, title: 'updated' }], next_before: 4 };
  const result = mergeInbox(page, prior);
  assert.deepEqual(result.items.map(item => item.title), ['new', 'updated', 'prior']);
  assert.equal(result.next_before, 3);
  assert.deepEqual(mergeInbox(page, result), result);
});

test('sprint displays elapsed time and deltas, preserving retirements and missing values', () => {
  assert.equal(finishTime({ position: 1, time: '33:38.998' }, 'ru'), '33:38,998');
  assert.equal(finishTime({ position: 2, time: '0:00.674', gap: '+0.674' }, 'ru'), '+0,674 с');
  assert.equal(finishTime({ position: 2, time: '1:00.674', gap: '—' }, 'en'), '+60.674 s');
  assert.equal(finishTime({ position: 20, status: 'Retired', time: '—' }, 'ru'), null);
  assert.equal(finishTime({ position: 3, time: null, gap: null }, 'ru'), null);
});

test('latest published session retains exact season, round and practice, including between seasons', () => {
  assert.equal(resultLink({season:2026,round:2,session:'sprint'},2027), '/sprint-results?season=2026&round=2');
  assert.equal(resultLink({season:2026,round:23,session:'practice',practice:3},2027), '/practice-results?season=2026&round=23&session=3');
  assert.equal(resultLink(null,2026), '/season?year=2026&filter=past');
});
