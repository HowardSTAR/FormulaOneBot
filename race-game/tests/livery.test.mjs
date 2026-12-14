import assert from 'node:assert/strict';
import test from 'node:test';
import { loadTs } from './support/modules.mjs';
const { recolour } = await loadTs(new URL('../src/livery.ts', import.meta.url));
test('A livery changes the body while preserving rubber, neutral stripes, glass highlights and alpha', () => {
  const base = new Uint8ClampedArray([
    10, 180, 185, 210, 24, 23, 25, 255, 253, 248, 244, 255, 0, 209, 211, 0,
  ]);
  const result = base.slice();
  recolour(result, '#ff4400');
  assert.ok(result[0] > result[1] && result[1] > result[2]);
  assert.deepEqual(result.slice(3), base.slice(3));
  recolour(base, 'no-colour');
  assert.deepEqual([...base.slice(0, 4)], [10, 180, 185, 210]);
});
