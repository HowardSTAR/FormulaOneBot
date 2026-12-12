import test from 'node:test';
import assert from 'node:assert/strict';
import { deviceType, platform, screenContext } from '../src/helpers/analyticsContext.ts';

test('device and client are independent, Telegram wins over standalone', () => {
  assert.equal(platform(true, true), 'telegram');
  assert.equal(platform(false, true), 'pwa');
  assert.equal(platform(false, false), 'browser');
  assert.equal(deviceType('Macintosh', 5), 'tablet');
  assert.equal(deviceType('Macintosh', 0), 'desktop');
  assert.equal(deviceType('iPhone Mobile', 1), 'mobile');
  assert.equal(deviceType('Android', 1), 'tablet');
  assert.equal(deviceType('Android Mobile', 1), 'mobile');
  assert.equal(deviceType('', 0), 'unknown');
});

test('same-path results, direct links and section navigation have safe identities', () => {
  const view = (search: string) => screenContext('/next-race', search);
  assert.equal(view('').action, 'schedule_open');
  assert.equal(view('?results=1').action, 'results_open');
  assert.notEqual(view('?session=fp1').key, view('?session=race').key);
  assert.deepEqual(view('?session=race&token=secret'), view('?session=race'));
  assert.deepEqual(view('?session=secret'), view(''));
  assert.equal(screenContext('/season', '?year=2027').action, 'schedule_open');
  assert.equal(screenContext('/season', '?filter=past').action, 'results_open');
  assert.equal(screenContext('/race-results', '').action, 'results_open');
  assert.equal(screenContext('/predictions', '?tab=form').action, 'predictions_open');
});
