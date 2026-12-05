import {clamp, constrainRange, FULL_RANGE} from './spectrumData.js';

const SPAN_TOLERANCE_HZ = 1e-5;
const DECADE_STEPS = [1, 1.25, 1.6, 2, 2.5, 3.2, 4, 5, 6.3, 8];
const DISPLAY_SPANS = Array.from({length: 7}, (_, i) => 10 ** (i + 3))
  .flatMap(decade => DECADE_STEPS.map(step => Math.round(decade * step)));

export function stepFrequencyZoom(view, fraction, direction, minSpan, fixedSpans = [], limits = FULL_RANGE) {
  const [low, high] = view ?? limits;
  const maxSpan = limits[1] - limits[0];
  const span = high - low;
  const minimum = clamp(Math.ceil(minSpan), 1, maxSpan);
  // Prefer the receiver thresholds when a regular display step is nearby.
  const spans = DISPLAY_SPANS.filter(candidate => fixedSpans.every(fixed =>
    Math.max(candidate, fixed) >= 1.1 * Math.min(candidate, fixed)));
  const stops = [minimum, maxSpan, ...spans, ...fixedSpans];
  const next = direction < 0
    ? Math.max(...stops.filter(stop => stop >= minimum && stop < span - SPAN_TOLERANCE_HZ))
    : Math.min(...stops.filter(stop => stop >= minimum && stop <= maxSpan && stop > span + SPAN_TOLERANCE_HZ));
  if (!Number.isFinite(next)) return view;
  // Keep the pointed-at frequency in place and choose an exact span in whole Hz.
  const start = Math.round(low + fraction * (span - next));
  return constrainRange(start, start + next, minimum, limits);
}
