import {clamp, LEFT_MARGIN, RIGHT_MARGIN} from './spectrumData.js';

const LABEL_HEIGHT = 22;
const LABEL_GAP = 6;
const TAIL_GAP = 14;

function bookmarkPower(hz, {dataLow, dataHigh, values}) {
  if (hz < dataLow || hz > dataHigh || dataHigh <= dataLow || !values.length) return null;
  const bin = Math.min(Math.floor((hz - dataLow) / (dataHigh - dataLow) * values.length), values.length - 1);
  return Number.isFinite(values[bin]) ? values[bin] : null;
}

export function smoothBookmarkPowers(bookmarks, data, previous) {
  const oldData = previous?.data;
  const sameTrace = oldData && oldData.dataLow === data.dataLow && oldData.dataHigh === data.dataHigh
    && oldData.values.length === data.values.length && oldData.leg === data.leg;
  const nextFrame = oldData?.values !== data.values;
  const powers = new Map();
  for (const {frequency_hz: hz} of bookmarks) {
    if (powers.has(hz)) continue;
    const measured = bookmarkPower(hz, data);
    if (measured == null) continue;
    const last = sameTrace ? previous.powers.get(hz) : undefined;
    if (last === undefined) {
      powers.set(hz, measured);
    } else {
      const change = measured - last;
      powers.set(hz, nextFrame && Math.abs(change) > 1.5 ? last + change * 0.25 : last);
    }
  }
  return powers;
}

/** Use the selected trace for power and keep the tail on the exact frequency. */
export function bookmarkAnchor(bookmark, data, layout, power, powers) {
  const {frequency_hz: hz} = bookmark;
  const {low, high} = data;
  if (!Number.isFinite(hz) || hz < low || hz > high || high <= low) return null;
  const bottom = layout.height - 34;
  const measured = bookmarkPower(hz, data);
  const level = powers?.get(hz) ?? measured;
  const fraction = level == null ? 0 : clamp((level - power.low) / power.span, 0, 1);
  return {...bookmark,
    x: LEFT_MARGIN + (hz - low) / (high - low) * (layout.width - LEFT_MARGIN - RIGHT_MARGIN),
    y: bottom - fraction * (bottom - layout.top),
    power: measured,
  };
}

function nearestFlagTop(preferred, top, bottom, blocked) {
  blocked.sort((a, b) => a.top - b.top);
  // Prefer the space above when two slots are nearly equidistant.
  const distance = candidate => Math.abs(candidate - preferred) + (candidate > preferred ? LABEL_GAP : 0);
  let start = top;
  let best = null;
  for (const interval of [...blocked, {top: bottom, bottom}]) {
    const end = Math.min(bottom, interval.top) - LABEL_HEIGHT;
    if (end >= start) {
      const candidate = clamp(preferred, start, end);
      if (best == null || distance(candidate) < distance(best)) best = candidate;
    }
    start = Math.max(start, interval.bottom);
  }
  return best;
}

/** Pack each label near its signal and let nearby bookmarks share a flag when space runs out. */
export function placeBookmarkFlags(bookmarks, data, layout, power, powers) {
  const plotRight = layout.width - RIGHT_MARGIN;
  const plotBottom = layout.height - 34;
  const plotWidth = plotRight - LEFT_MARGIN;
  if (plotWidth < 1 || plotBottom - layout.top < LABEL_HEIGHT) return [];
  const anchors = bookmarks.map(bookmark => bookmarkAnchor(bookmark, data, layout, power, powers))
    .filter(Boolean).sort((a, b) => a.x - b.x || a.id.localeCompare(b.id));
  const width = Math.min(156, Math.max(108, plotWidth / 2 - TAIL_GAP), plotWidth);
  const flags = [];
  for (const anchor of anchors) {
    const spaceLeft = anchor.x - LEFT_MARGIN;
    const spaceRight = plotRight - anchor.x;
    const fitsBeside = Math.max(spaceLeft, spaceRight) >= width + TAIL_GAP;
    const left = fitsBeside
      ? (spaceLeft > spaceRight ? anchor.x - width - TAIL_GAP : anchor.x + TAIL_GAP)
      : clamp(anchor.x - width / 2, LEFT_MARGIN, plotRight - width);
    const preferred = fitsBeside ? anchor.y - LABEL_HEIGHT / 2 : anchor.y - TAIL_GAP - LABEL_HEIGHT;
    const labels = flags.filter(flag => flag.left < left + width + LABEL_GAP && flag.left + flag.width + LABEL_GAP > left)
      .map(flag => ({top: flag.top - LABEL_GAP, bottom: flag.top + flag.height + LABEL_GAP}));
    const markers = anchors.filter(member => member.x >= left - LABEL_GAP && member.x <= left + width + LABEL_GAP)
      .map(member => ({top: member.y - LABEL_GAP, bottom: member.y + LABEL_GAP}));
    const top = nearestFlagTop(preferred, layout.top, plotBottom, [...labels, ...markers])
      ?? nearestFlagTop(preferred, layout.top, plotBottom, labels);
    if (top != null) {
      flags.push({members: [anchor], left, top, width, height: LABEL_HEIGHT});
      continue;
    }
    const distance = flag => Math.abs(flag.members[0].x - anchor.x);
    const nearest = flags.reduce((best, flag) => distance(flag) < distance(best) ? flag : best);
    nearest.members.push(anchor);
  }
  return flags;
}
