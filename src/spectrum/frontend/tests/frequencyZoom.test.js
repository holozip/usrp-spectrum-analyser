import assert from 'node:assert/strict';
import test from 'node:test';
import {stepFrequencyZoom} from '../src/frequencyZoom.js';
import {FULL_RANGE} from '../src/spectrumData.js';

test('zoom visits every receiver threshold in both directions with rounded stops between them', () => {
  const fixed = [1e6, 1.1e6, 1.3e6, 1.6e6, 2e6, 2.6e6, 4e6, 8e6, 22e6, 28e6, 32e6, 36e6, 56e6];
  const span = ([low, high]) => high - low;
  const start = [100e6, 163e6];
  const fraction = 0.43;
  const anchor = start[0] + fraction * span(start);
  const widths = [span(start)];
  let view = start;
  while (span(view) > fixed[0]) {
    view = stepFrequencyZoom(view, fraction, -1, 2_000, fixed);
    assert.ok(span(view) < widths.at(-1));
    assert.ok(Number.isInteger(view[0]) && Number.isInteger(view[1]));
    assert.ok(Math.abs(view[0] + fraction * span(view) - anchor) < 10);
    widths.push(span(view));
  }
  assert.deepEqual(widths.filter(width => fixed.includes(width)), [...fixed].reverse());
  assert.ok(widths.includes(6.3e6));
  for (const width of widths.slice(0, -1).reverse()) {
    view = stepFrequencyZoom(view, fraction, 1, 2_000, fixed);
    assert.equal(span(view), width);
  }
});

test('zoom snaps an arbitrary range without moving past the receiver band or minimum span', () => {
  const [low, high] = FULL_RANGE;
  assert.deepEqual(stepFrequencyZoom([high - 1.72e6, high], 1, -1, 2_000), [high - 1.6e6, high]);
  assert.deepEqual(stepFrequencyZoom([low, low + 3_200], 0, -1, 3_100.8), [low, low + 3_101]);
  const minimum = [low, low + 3_101];
  assert.equal(stepFrequencyZoom(minimum, 0, -1, 3_100.8), minimum);
  assert.equal(stepFrequencyZoom([low, low + 5e9], 0, 1, 2_000), null);
});

test('inspection zoom is bounded by the capture and can restore its full band', () => {
  const capture = [100e6, 156e6];
  const narrow = stepFrequencyZoom(capture, 1, -1, 30_000, [], capture);
  assert.deepEqual(narrow, [106e6, 156e6]);
  assert.deepEqual(stepFrequencyZoom(narrow, 1, 1, 30_000, [], capture), capture);
  assert.equal(stepFrequencyZoom(capture, 0.5, 1, 30_000, [], capture), capture);
});
