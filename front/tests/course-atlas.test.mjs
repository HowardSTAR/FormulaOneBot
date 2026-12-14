import { build } from 'esbuild';
import assert from 'node:assert/strict';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const { outputFiles } = await build({
  entryPoints: [fileURLToPath(new URL('../src/assets/courseMaps.ts', import.meta.url))],
  bundle: true,
  format: 'esm',
  write: false,
});
const { courses, mapForEvent, outlineSvg } = await import(
  'data:text/javascript;base64,' + Buffer.from(outputFiles[0].contents).toString('base64')
);

test('All 27 venues in the two published calendars have numbered, sourced geometry', () => {
  assert.equal(courses.size, 27);
  for (const [event, data] of courses) {
    assert.equal(data.sectors.length, 3, event);
    assert.equal(new URL(data.source).hostname, 'www.fia.com');
    assert.ok(data.corners.length >= 10);
    assert.deepEqual(
      data.corners.map((c) => c[0]),
      Array.from({ length: data.corners.length }, (_, i) => i + 1),
    );
    const [x, y, w, h] = data.viewBox.split(' ').map(Number);
    for (const [, u, v] of data.corners) assert.ok(u > x && u < x + w && v > y && v < y + h, event);
    assert.ok(data.pitLane && data.direction && data.finish.every(Number.isFinite));
    assert.equal(outlineSvg(event).match(/M/g)?.length, 1, 'one continuous stroke for ' + event);
    assert.doesNotMatch(outlineSvg(event), /undefined|NaN|Infinity/);
    if (data.timing) {
      assert.ok(data.timing.length && data.timing.flat(2).every(Number.isFinite));
      assert.equal(data.apex.length, data.corners.length);
      const points = data.sectors.map((path) => path.match(/-?\d+,-?\d+/g));
      for (const [i, sector] of points.entries()) assert.equal(sector.at(-1), points[(i + 1) % 3][0], event);
      assert.ok(
        data.zones.every((z) => z.path.startsWith('M') && z.path.length > 9),
        event,
      );
    }
    assert.equal(data.zones.length === 0, event === 'Monaco Grand Prix', event);
  }
});
test('Venue and publication date survive event aliases and season changes', () => {
  assert.equal(mapForEvent('Bahrain Grand Prix', 2026, 'Kuala Lumpur').season, 2017);
  const sakhir = mapForEvent('Bahrain Grand Prix', 2027, 'Sakhir');
  assert.equal(sakhir.season, 2025);
  assert.equal(sakhir.timing.length, 3);
  assert.ok(sakhir.zones.every((z) => z.name.startsWith('DRS')));
  assert.equal(mapForEvent('Spanish Grand Prix', 2026, 'Barcelona'), null);
  assert.equal(mapForEvent('Spanish Grand Prix', 2025), null);
  assert.equal(mapForEvent('Spanish Grand Prix', 2026, 'Madrid').corners.length, 22);
  assert.equal(mapForEvent('constructor', 2027), null);
});
