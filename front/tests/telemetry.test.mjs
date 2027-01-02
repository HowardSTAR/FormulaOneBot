import test from 'node:test';
import assert from 'node:assert/strict';
import { loadTs } from './support/modules.mjs';
const { locationAt, playhead, matchesClock, projection, readingAt } = await loadTs(new URL('../src/pages/next-race/telemetry.ts', import.meta.url));

test('the map and telemetry share an instant, without bridging gaps', () => {
  const frame = {server_time: 20000, updated: 19000, buffer_ms: 7000, status: 'live'};
  const path = [[13000,10,20], [13250,40,70], [18000,400,700]];
  const car = {data:[[13000,256,7,10000,92,0,null],[13250,0,0,0,null,100,null]]};
  const t = playhead(frame, 125);
  assert.deepEqual(locationAt(path, t), [25,45]);
  assert.deepEqual(locationAt(path, t, false), [10,20]);
  assert.equal(locationAt(path, t + 3000), null);
  assert.equal(locationAt(path, t - 500), null);
  assert.equal(readingAt(car,t)[1],256);
  assert.equal(readingAt(car,t+150)[1],0);
  assert.equal(readingAt(car,t+3000),null);
  assert.equal(playhead(frame, 30000),19000);
  assert.equal(playhead({...frame, server_time: 26000}, 0), 19000);
});

test('reject other tracks and starts, fit rotated and partial routes', () => {
  const session = {season:2027,round:2,kind:'race',start:123};
  assert.ok(matchesClock({session},session));
  assert.ok(!matchesClock({session},{...session,start:124}));
  assert.ok(!matchesClock({session},{...session,kind:'sprint'}));
  const project = projection({track:[[10,10],[10,100]]});
  assert.deepEqual(project([10,55]),[320,180]);
  assert.equal(projection({track:[],drivers:[]}),null);
  assert.deepEqual(projection({track:[],drivers:[{path:[[1,0,0]]}]})([0,0]),[320,180]);
});
