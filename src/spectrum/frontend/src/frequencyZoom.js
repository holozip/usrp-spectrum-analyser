import {clamp, FULL_RANGE} from './spectrumData.js';

const FULL_SPAN = FULL_RANGE[1] - FULL_RANGE[0];
const SPAN_TOLERANCE_HZ = 1e-5;
const DECADE_STEPS = [1, 1.25, 1.6, 2, 2.5, 3.2, 4, 5, 6.3, 8];
const DISPLAY_SPANS = Array.from({length: 7}, (_, i) => 10 ** (i + 3))
  .flatMap(decade => DECADE_STEPS.map(step => Math.round(decade * step)));

export function stepFrequencyZoom(view, fraction, direction, minSpan, fixedSpans = []) {
  const [low, high] = view ?? FULL_RANGE;
  const span = high - low;
  const minimum = clamp(Math.ceil(minSpan), 1, FULL_SPAN);
  // Prefer the receiver thresholds when a regular display step is nearby.
  const spans = DISPLAY_SPANS.filter(candidate => fixedSpans.every(fixed =>
    Math.max(candidate, fixed) >= 1.1 * Math.min(candidate, fixed)));
  const stops = [minimum, FULL_SPAN, ...spans, ...fixedSpans];
  const next = direction < 0
    ? Math.max(...stops.filter(stop => stop >= minimum && stop < span - SPAN_TOLERANCE_HZ))
    : Math.min(...stops.filter(stop => stop >= minimum && stop <= FULL_SPAN && stop > span + SPAN_TOLERANCE_HZ));
  if (!Number.isFinite(next)) return view;
  if (next === FULL_SPAN) return null;
  // Keep the pointed-at frequency in place and send an exact span in whole Hz.
  const start = clamp(Math.round(low + fraction * (span - next)), FULL_RANGE[0], FULL_RANGE[1] - next);
  return [start, start + next];
}
