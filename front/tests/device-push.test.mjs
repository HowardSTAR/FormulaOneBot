import assert from 'node:assert/strict';
import test from 'node:test';
import { loadTs } from './support/modules.mjs';

const push = await loadTs(new URL('../src/helpers/devicePush.ts', import.meta.url),
  source => source.replace("import { apiRequest } from './api';", 'const apiRequest = (...args) => globalThis.pushApi(...args);'));

function fixture(t, status, rejectSave = false) {
  const calls = [];
  const subscription = (endpoint, key) => ({
    endpoint, options: { applicationServerKey: Uint8Array.of(key).buffer },
    toJSON: () => ({ keys: { p256dh: 'public', auth: 'auth' } }),
    unsubscribe: async () => { calls.push(['unsubscribe', endpoint]); return true; },
  });
  const old = subscription('old', 1);
  const reg = { pushManager: {
    getSubscription: async () => old,
    subscribe: async options => {
      assert.deepEqual([...options.applicationServerKey], [4]);
      return subscription('new', 4);
    },
  } };
  globalThis.window = { PushManager: class {} };
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: {
    ready: Promise.resolve(reg), getRegistration: async () => reg,
  } });
  globalThis.pushApi = async (path, body, method) => {
    calls.push([method, body.endpoint, body.application_server_key, body.switch_to_web]);
    if (path.endsWith('/status')) return status;
    if (rejectSave && method === 'POST') throw new Error('registration failed');
  };
  t.after(() => {
    delete globalThis.window;
    delete globalThis.pushApi;
    delete navigator.serviceWorker;
  });
  return { calls, old };
}

test('reconnect sends the actual browser key and replaces only the stale registration', async t => {
  const { calls, old } = fixture(t, { subscribed: true, needs_refresh: true });
  assert.equal(await push.accountSubscription(), old);
  assert.deepEqual(calls.shift(), ['POST', 'old', 'AQ', undefined]);
  const sub = await push.connectDevice('BA', false, assert.fail);
  assert.equal(sub.endpoint, 'new');
  assert.deepEqual(calls, [
    ['POST', 'old', 'AQ', undefined], ['DELETE', 'old', undefined, undefined],
    ['unsubscribe', 'old'], ['POST', 'new', 'BA', false],
  ]);
});

test('declining replacement preserves the other account on a shared browser', async t => {
  const { calls } = fixture(t, { subscribed: false });
  assert.equal(await push.connectDevice('BA', true, () => false), null);
  assert.equal(calls.length, 1);
});

test('channel change reuses a working subscription and preserves it on save errors', async t => {
  const { calls } = fixture(t, { subscribed: true }, true);
  await assert.rejects(push.connectDevice('AQ', true, assert.fail), /registration failed/);
  assert.deepEqual(calls, [['POST', 'old', 'AQ', undefined], ['POST', 'old', 'AQ', true]]);
});

test('failed replacement releases the new browser subscription', async t => {
  const { calls } = fixture(t, { subscribed: true, delivery_error: true }, true);
  await assert.rejects(push.connectDevice('BA', false, assert.fail), /registration failed/);
  assert.deepEqual(calls.at(-1), ['unsubscribe', 'new']);
});
