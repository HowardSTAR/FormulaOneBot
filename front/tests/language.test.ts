import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { translate, type TranslationCatalog } from '../src/helpers/language.ts';

const catalog: TranslationCatalog = JSON.parse(readFileSync(new URL('../src/locales/en.json', import.meta.url), 'utf8'));
const placeholders = (message: string) => [...message.matchAll(/\{\{\d+\}\}/g)].map(match => match[0]).sort();

test('English templates preserve the original placeholders', () => {
  for (const [russian, english] of Object.entries(catalog)) {
    assert.deepEqual(placeholders(english), placeholders(russian), russian);
  }
});

test('switching languages preserves data, interpolation, and Russian fallback', () => {
  const message = 'Этап {{0}} · {{1}}';
  assert.equal(translate('en', message, [12, 'British Grand Prix'], catalog), 'Round 12 · British Grand Prix');
  assert.equal(translate('ru', message, [12, 'British Grand Prix'], catalog), 'Этап 12 · British Grand Prix');
  assert.equal(translate('en', 'Silverstone', undefined, catalog), 'Silverstone');
  assert.equal(translate('en', null, undefined, catalog), null);
});
