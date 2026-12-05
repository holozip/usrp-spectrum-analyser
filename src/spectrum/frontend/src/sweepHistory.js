import {clamp, sameRange} from './spectrumData.js';
import {createSweepHistoryStorage} from './sweepHistoryStorage.js';

export const HISTORY_DURATION = 10 * 60 * 1000;
const MAX_BYTES = 96 * 1024 * 1024;
const MAX_CAPTURES = 16_384;
const HISTORY_BINS = 2048;
export const HISTORY_BLOCK_SIZE = 32;
const RECENT_BLOCKS = 8;
const READ_CACHE_BLOCKS = 8;
export const HISTORY_POWER_OFFSET = 201;

export function encodeHistoryPower(power) {
  return Number.isFinite(power) ? clamp(Math.round(power) + HISTORY_POWER_OFFSET, 1, 255) : 0;
}

// Preserve the strongest bin in each group, including short bursts in waterfall detail.
function packPower(levels, overview) {
  const values = levels?.find(bins => bins.length <= 2 * HISTORY_BINS) ?? levels?.at(-1) ?? overview;
  if (!values?.length) return null;
  const packed = new Uint8Array(Math.min(values.length, HISTORY_BINS));
  for (let bin = 0, first = 0; bin < packed.length; bin++) {
    const end = Math.floor((bin + 1) * values.length / packed.length);
    let peak = -Infinity;
    for (; first < end; first++) {
      if (Number.isFinite(values[first])) peak = Math.max(peak, values[first]);
    }
    packed[bin] = encodeHistoryPower(peak);
  }
  return packed;
}

function unpackPower(packed) {
  return Float32Array.from(packed, value => value ? value - HISTORY_POWER_OFFSET : -Infinity);
}

function packTrace(trace) {
  return {power: packPower(trace.levels, trace.trace), peaks: packPower(trace.peakLevels)};
}

function unpackTrace({power, peaks}) {
  const trace = unpackPower(power);
  return {trace, levels: [trace], peakLevels: peaks && [unpackPower(peaks)]};
}

export function restoreCapture({metadata, raw, image}) {
  return {
    ...metadata, ...unpackTrace(raw),
    imageSet: image && Object.fromEntries(Object.entries(image).map(([leg, trace]) => [leg, unpackTrace(trace)])),
  };
}

const blockNumber = id => Math.floor((id - 1) / HISTORY_BLOCK_SIZE);

export function createSweepHistory(storage = createSweepHistoryStorage()) {
  const index = new Map();
  const recent = new Map();
  const readCache = new Map();
  const reads = new Map();
  const writes = new Set();
  const listeners = new Set();
  let disk = storage;
  let nextId = 1;
  let firstId = 1;
  let bytes = 0;

  function bounds() {
    return {entry: index.get(nextId - 1), oldest: index.get(firstId), memoryOnly: !disk};
  }

  function expireBefore(id) {
    while (firstId < id) {
      bytes -= index.get(firstId).size;
      index.delete(firstId++);
    }
  }

  function fallBackToMemory() {
    if (!disk) return;
    void disk.close().catch(() => {});
    disk = null;
    readCache.clear();
    expireBefore(Math.max(firstId, recent.keys().next().value * HISTORY_BLOCK_SIZE + 1));
    for (const listener of listeners) listener(bounds());
  }

  function write(block) {
    writes.add(block.number);
    void disk.write(block, blockNumber(firstId)).catch(fallBackToMemory).finally(() => writes.delete(block.number));
  }

  function append(frame, view, time = Date.now(), elapsed = Math.round(performance.now())) {
    const {number, low, high, capture_focus, antenna, gain, fft_averages, continuous,
      rate_hz, master_clock_hz, fft_size, full_window, gaps, hops, seconds, waterfall_peaks} = frame;
    const metadata = {number, low, high, capture_focus, antenna, gain, fft_averages, continuous,
      rate_hz, master_clock_hz, fft_size, full_window, gaps, hops, seconds, waterfall_peaks};
    const raw = packTrace(frame);
    const waterfall = packPower(frame.waterfallLevels);
    const image = frame.imageSet && Object.fromEntries(
      Object.entries(frame.imageSet).map(([leg, trace]) => [leg, packTrace(trace)]));
    const traces = [raw, ...Object.values(image ?? {})];
    const size = traces.reduce((total, {power, peaks}) => total + power.byteLength + (peaks?.byteLength ?? 0),
      waterfall?.byteLength ?? 0);
    const previous = index.get(nextId - 1);
    const header = {id: nextId++, time, elapsed: Math.max(elapsed, (previous?.elapsed ?? -1) + 1), size};
    index.set(header.id, header);
    bytes += size;

    const blockId = blockNumber(header.id);
    let block = recent.get(blockId);
    if (!block) {
      block = {number: blockId, entries: []};
      recent.set(blockId, block);
    }
    block.entries.push({...header, view, metadata, raw, waterfall, image});

    while (header.elapsed - index.get(firstId).elapsed > HISTORY_DURATION || bytes > MAX_BYTES || index.size > MAX_CAPTURES) {
      expireBefore(firstId + 1);
    }

    // A stalled database must not build an unbounded backlog of packed rows.
    if (disk && recent.size > RECENT_BLOCKS && writes.has(recent.keys().next().value)) fallBackToMemory();
    const recentLimit = disk ? RECENT_BLOCKS : RECENT_BLOCKS + READ_CACHE_BLOCKS;
    while (recent.size > recentLimit) recent.delete(recent.keys().next().value);
    if (!disk) expireBefore(Math.max(firstId, recent.keys().next().value * HISTORY_BLOCK_SIZE + 1));
    if (disk && block.entries.length === HISTORY_BLOCK_SIZE) write(block);
    return bounds();
  }

  function fromBlock(block, id) {
    return block?.entries[(id - 1) % HISTORY_BLOCK_SIZE];
  }

  function get(id) {
    if (!index.has(id)) return undefined;
    const number = blockNumber(id);
    return fromBlock(recent.get(number) ?? readCache.get(number), id);
  }

  async function load(id, signal) {
    const available = get(id);
    if (available || !disk || !index.has(id) || signal?.aborted) return signal?.aborted ? undefined : available;
    const number = blockNumber(id);
    while (!signal?.aborted && !reads.has(number) && reads.size >= 2) await Promise.race(reads.values());
    if (signal?.aborted) return;
    const cached = get(id);
    if (cached || !disk || !index.has(id)) return cached;
    let reading = reads.get(number);
    if (!reading) {
      reading = disk.read(number).then(block => {
        if (!disk) return;
        if (!block) {
          if (index.has(id)) fallBackToMemory();
          return;
        }
        readCache.set(number, block);
        if (readCache.size > READ_CACHE_BLOCKS) readCache.delete(readCache.keys().next().value);
      }).catch(fallBackToMemory).finally(() => reads.delete(number));
      reads.set(number, reading);
    }
    await reading;
    return signal?.aborted ? undefined : get(id);
  }

  function nearest(elapsed, first, last) {
    first = Math.max(firstId, first);
    last = Math.max(first, last);
    while (first < last) {
      const middle = Math.floor((first + last) / 2);
      if (index.get(middle).elapsed < elapsed) first = middle + 1;
      else last = middle;
    }
    const after = index.get(first);
    const before = index.get(first - 1);
    return before && elapsed - before.elapsed < after.elapsed - elapsed ? before : after;
  }

  return {
    append, get, load, at: id => index.get(id), nearest,
    onFallback(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    close() {
      if (disk) void disk.close().catch(() => {});
    },
  };
}

export function sameWaterfallSeries(first, second) {
  return first.low === second.low && first.high === second.high && first.antenna === second.antenna
    && first.gain === second.gain && first.fft_averages === second.fft_averages
    && Boolean(first.continuous) === Boolean(second.continuous) && sameRange(first.capture_focus, second.capture_focus);
}
