import assert from 'node:assert/strict';
import test from 'node:test';
import {createSweepHistory, HISTORY_BLOCK_SIZE, HISTORY_DURATION, HISTORY_POWER_OFFSET, restoreCapture} from '../src/sweepHistory.js';

function frame(number, values) {
  return {number, low: 130e6, high: 132e6, trace: values, levels: [values]};
}

test('display history seeks by elapsed time and evicts expired captures', () => {
  const history = createSweepHistory(null);
  const values = Float32Array.of(-100);
  const first = history.append(frame(50, values), null, 1000, 0).entry;
  const inside = history.append(frame(51, values), null, 1500, 500).entry;
  const newest = history.append(frame(1, values), null, 2000, HISTORY_DURATION + 1);

  assert.equal(newest.oldest, inside);
  assert.equal(history.get(first.id), undefined);
  assert.equal(history.nearest(0, first.id, newest.entry.id), inside);
  assert.equal(history.nearest(HISTORY_DURATION, inside.id, newest.entry.id), newest.entry);
  assert.equal(restoreCapture(history.get(newest.entry.id)).number, 1);
});

test('archiving preserves strongest bins, no-data gaps and waterfall-only bursts', () => {
  const history = createSweepHistory(null);
  const values = new Float32Array(4096).fill(-95.2);
  values[0] = -18.4;
  values.fill(-Infinity, 2, 4);
  const waterfall = values.slice();
  waterfall[4] = -25;
  const {entry} = history.append({...frame(1, values), waterfallLevels: [waterfall]}, [130e6, 132e6]);
  const capture = history.get(entry.id);
  const {trace} = restoreCapture(capture);

  assert.equal(trace.length, 2048);
  assert.deepEqual(Array.from(trace.slice(0, 3)), [-18, -Infinity, -95]);
  assert.equal(capture.waterfall[2] - HISTORY_POWER_OFFSET, -25);
});

test('a cold seek reads only its block and concurrent reads of that block share the request', async () => {
  const blocks = new Map();
  const reads = [];
  const history = createSweepHistory({
    async write(block) { blocks.set(block.number, structuredClone(block)); },
    async read(number) { reads.push(number); return blocks.get(number); },
    async close() {},
  });
  const values = Float32Array.of(-100);
  for (let number = 1; number <= 10 * HISTORY_BLOCK_SIZE; number++) {
    history.append(frame(number, values), null);
    await Promise.resolve();
  }

  assert.equal(history.get(1), undefined);
  assert.equal(history.nearest(0, 1, 10 * HISTORY_BLOCK_SIZE).id, 1);
  assert.deepEqual(reads, []);
  const [first, second] = await Promise.all([history.load(1), history.load(2)]);
  assert.equal(first.id, 1);
  assert.equal(second.id, 2);
  assert.equal(history.get(1), first);
  assert.deepEqual(reads, [0]);
});

test('a failed disk write leaves a limited in-memory buffer available', async () => {
  const history = createSweepHistory({
    async write() { throw new Error('Quota exceeded'); },
    async close() {},
  });
  const fallback = new Promise(resolve => history.onFallback(resolve));
  const values = Float32Array.of(-110);
  for (let number = 1; number <= HISTORY_BLOCK_SIZE; number++) history.append(frame(number, values), null);
  assert.equal((await fallback).memoryOnly, true);

  let bounds;
  for (let number = HISTORY_BLOCK_SIZE + 1; number <= 17 * HISTORY_BLOCK_SIZE; number++) {
    bounds = history.append(frame(number, values), null);
  }
  assert.equal(bounds.oldest.id, HISTORY_BLOCK_SIZE + 1);
  assert.equal(await history.load(1), undefined);
  assert.equal((await history.load(bounds.entry.id)).raw.power[0] - HISTORY_POWER_OFFSET, -110);
});
