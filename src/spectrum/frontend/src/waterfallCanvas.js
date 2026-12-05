import {clamp} from './spectrumData.js';
import {encodeHistoryPower, HISTORY_BLOCK_SIZE, HISTORY_POWER_OFFSET, sameWaterfallSeries} from './sweepHistory.js';

const DETAIL_BYTES = 8 * 1024 * 1024;
const DETAIL_ROW_BINS = 32_768;
const DETAIL_ROWS = 1024;

function createPalette() {
  const canvas = document.createElement('canvas');
  canvas.width = 256;
  canvas.height = 1;
  const context = canvas.getContext('2d');
  const gradient = context.createLinearGradient(0, 0, 256, 0);
  const stops = ['#141c2b', '#265382', '#11a9a4', '#f1be61', '#fff2d7'];
  stops.forEach((color, index) => gradient.addColorStop(index / (stops.length - 1), color));
  context.fillStyle = gradient;
  context.fillRect(0, 0, canvas.width, 1);
  return new Uint32Array(context.getImageData(0, 0, canvas.width, 1).data.buffer);
}

function captureDetail(entry, low, high, levels, leg) {
  const {low: captureLow, high: captureHigh} = entry.metadata;
  const firstHz = Math.max(captureLow, low);
  const lastHz = Math.min(captureHigh, high);
  if (firstHz >= lastHz) return null;

  // Keep a little data on either side of the view for small pans and zoom changes.
  const padding = (lastHz - firstHz) / 4;
  const start = Math.max(captureLow, firstHz - padding);
  const end = Math.min(captureHigh, lastHz + padding);
  const span = captureHigh - captureLow;
  const values = levels.find(bins => bins.length * (end - start) / span <= DETAIL_ROW_BINS - 2) ?? levels.at(-1);
  if (!values) return null;
  const spacing = span / values.length;
  const group = Math.max(1, Math.ceil((end - start) / spacing / (DETAIL_ROW_BINS - 2)));
  const step = spacing * group;
  const first = Math.max(0, Math.floor((start - captureLow) / step) * group);
  const last = Math.min(values.length, Math.ceil((end - captureLow) / step) * group);
  const bins = new Uint8Array(Math.ceil((last - first) / group));
  for (let index = 0; index < bins.length; index++) {
    const offset = first + index * group;
    for (let bin = offset; bin < Math.min(last, offset + group); bin++) {
      bins[index] = Math.max(bins[index], encodeHistoryPower(values[bin]));
    }
  }
  return {bins, low: captureLow + first * spacing, high: last === values.length ? captureHigh : captureLow + last * spacing,
    step, leg};
}

function coversView(detail, entry, low, high, leg) {
  return detail && detail.leg === leg && detail.low <= Math.max(entry.metadata.low, low) + 1e-6
    && detail.high >= Math.min(entry.metadata.high, high) - 1e-6;
}

function projectRow(entry, low, high, leg, powers, detail, projections) {
  const overview = leg ? entry.image?.[leg]?.power ?? (leg === 'C' && entry.image ? entry.raw.power : null)
    : entry.waterfall ?? entry.raw.power;
  const span = entry.metadata.high - entry.metadata.low;
  const sufficientOverview = overview && overview.length * (high - low) >= 2 * powers.length * span;
  const fine = !sufficientOverview && coversView(detail, entry, low, high, leg) ? detail : null;
  const bins = fine?.bins ?? overview;
  powers.fill(0);
  if (!bins) return;

  const {low: dataLow, high: dataHigh} = fine ?? entry.metadata;
  if (low >= dataHigh || high <= dataLow) return;
  const binsPerHz = fine ? 1 / fine.step : bins.length / (dataHigh - dataLow);
  const key = `${dataLow}/${binsPerHz}/${bins.length}`;
  let projection = projections.get(key);
  if (!projection) {
    const binsPerPixel = (high - low) / powers.length * binsPerHz;
    const start = (low - dataLow) * binsPerHz;
    const starts = new Int32Array(powers.length);
    const stops = new Int32Array(powers.length);
    for (let column = 0; column < powers.length; column++) {
      const edge = start + column * binsPerPixel;
      starts[column] = Math.max(0, Math.floor(edge));
      stops[column] = Math.min(bins.length, Math.ceil(edge + binsPerPixel));
    }
    projection = {starts, stops};
    if (projections.size === 16) projections.delete(projections.keys().next().value);
    projections.set(key, projection);
  }
  const {starts, stops} = projection;
  for (let column = 0; column < powers.length; column++) {
    let power = 0;
    for (let bin = starts[column]; bin < stops[column]; bin++) power = Math.max(power, bins[bin]);
    powers[column] = power;
  }
}

function followsCapture(newer, older) {
  return newer.metadata.number > older.metadata.number && Boolean(newer.image) === Boolean(older.image)
    && sameWaterfallSeries(newer.metadata, older.metadata);
}

export function createWaterfallCanvas(canvas, container, onSignalAvailability) {
  const context = canvas.getContext('2d');
  const width = canvas.width;
  const palette = createPalette();
  const topPowers = new Uint8Array(width);
  const scratch = new Uint8Array(width);
  const colors = new Uint32Array(256);
  const strip = context.createImageData(width, HISTORY_BLOCK_SIZE);
  const pixels = new Uint32Array(strip.data.buffer);
  const projections = new Map();
  const recentDetail = new Map();
  let detailBytes = 0;
  let current;
  let archive;
  let archiveView;
  let archiveSurface;
  let archiveDirty = true;
  let painting;
  let hasSignal = false;

  function rememberDetail(entry, low, high, leg, levels) {
    const detail = captureDetail(entry, low, high, levels, leg);
    if (!detail) return;
    const previous = recentDetail.get(entry.id);
    if (coversView(previous, entry, low, high, leg) && previous.step <= detail.step) return;
    if (previous) {
      detailBytes -= previous.bins.length;
      recentDetail.delete(entry.id);
    }
    recentDetail.set(entry.id, detail);
    detailBytes += detail.bins.length;
    while (recentDetail.size > DETAIL_ROWS || detailBytes > DETAIL_BYTES) {
      const [id, oldest] = recentDetail.entries().next().value;
      recentDetail.delete(id);
      detailBytes -= oldest.bins.length;
    }
  }

  function colorRow(powers, row = 0) {
    const offset = row * width;
    for (let column = 0; column < width; column++) pixels[offset + column] = colors[powers[column]];
  }

  function stopPainting() {
    if (!painting) return;
    painting.controller.abort();
    cancelAnimationFrame(painting.animation);
    painting = null;
  }

  function paintRows(job) {
    const {entry, get, load, firstId, low, high, leg, reviewing} = current;
    const start = entry.id - job.id;
    let rows = 0;
    let missing = false;
    for (; rows < strip.height && start + rows < canvas.height && job.id >= firstId; rows++) {
      const older = job.id === entry.id ? entry : get(job.id);
      if (!older) {
        missing = true;
        break;
      }
      if (!reviewing && job.newer && !followsCapture(job.newer, older)) {
        stopPainting();
        break;
      }
      if (job.id !== entry.id) projectRow(older, low, high, leg, scratch, recentDetail.get(job.id), projections);
      colorRow(job.id === entry.id ? topPowers : scratch, rows);
      job.newer = older;
      job.id--;
    }
    if (rows) context.putImageData(strip, 0, start, 0, 0, width, rows);
    if (painting !== job) return;
    if (missing) {
      void load(job.id, job.controller.signal).then(loaded => {
        if (painting !== job) return;
        if (loaded) job.animation = requestAnimationFrame(() => paintRows(job));
        else stopPainting();
      });
    } else if (start + rows < canvas.height && job.id >= firstId) {
      job.animation = requestAnimationFrame(() => paintRows(job));
    } else {
      stopPainting();
    }
  }

  function repaint(first = current?.entry?.id, clear = true) {
    stopPainting();
    if (clear) context.clearRect(0, 0, width, canvas.height);
    if (first === undefined) return;
    painting = {id: first, newer: null, controller: new AbortController()};
    paintRows(painting);
  }

  function resize() {
    const {top, bottom} = container.getBoundingClientRect();
    const scale = window.devicePixelRatio;
    // Align both edges to device pixels so one capture stays exactly one row high.
    const firstRow = Math.ceil(top * scale);
    const height = Math.max(1, Math.floor(bottom * scale) - firstRow);
    canvas.style.top = (firstRow / scale - top) + 'px';
    canvas.style.height = (height / scale) + 'px';
    if (height === canvas.height) return;
    canvas.height = height;
    if (archive) paintArchive();
    else repaint();
  }

  function setLimits(low, high) {
    for (let power = 1; power < colors.length; power++) {
      const index = Math.round(255 * clamp((power - HISTORY_POWER_OFFSET - low) / (high - low), 0, 1));
      colors[power] = palette[index];
    }
    archiveDirty = true;
    if (archive) paintArchive();
    else repaint(current?.entry?.id, false);
  }

  function paintArchive() {
    context.clearRect(0, 0, width, canvas.height);
    if (!archive?.rows) return;
    const visible = Math.min(canvas.height, archive.rows);
    if (archiveDirty) {
      archiveSurface ??= document.createElement('canvas');
      if (archiveSurface.width !== width) archiveSurface.width = width;
      if (archiveSurface.height !== archive.rows) archiveSurface.height = archive.rows;
      const drawing = archiveSurface.getContext('2d');
      for (let first = 0; first < archive.rows; first += strip.height) {
        const count = Math.min(strip.height, archive.rows - first);
        for (let row = 0; row < count; row++) {
          const offset = (first + row) * width;
          colorRow(archive.values.subarray(offset, offset + width), row);
        }
        drawing.putImageData(strip, 0, first, 0, 0, width, count);
      }
      archiveDirty = false;
    }
    const [low, high] = archiveView;
    const first = Math.max(low, archive.low);
    const last = Math.min(high, archive.high);
    if (first >= last) return;
    const source = width / (archive.high - archive.low);
    const target = width / (high - low);
    // Reuse overlapping pixels while the receiver prepares bins for the new range.
    context.save();
    context.imageSmoothingEnabled = false;
    context.drawImage(archiveSurface, (first - archive.low) * source, 0, (last - first) * source, visible,
      (first - low) * target, 0, (last - first) * target, visible);
    context.restore();
  }

  function showArchive(raster, low, high) {
    if (!current && archive === raster && archiveView?.[0] === low && archiveView[1] === high) return false;
    stopPainting();
    current = null;
    archiveDirty ||= archive !== raster;
    archive = raster?.width === width ? raster : null;
    archiveView = [low, high];
    paintArchive();
    if (archive) topPowers.set(archive.values.subarray(0, width));
    updateSignalAvailability(Boolean(archive && topPowers.some(Boolean)));
    return hasSignal && archive.low === low && archive.high === high;
  }

  function updateSignalAvailability(available) {
    if (available === hasSignal) return;
    hasSignal = available;
    onSignalAvailability(available);
  }

  function signalLevels() {
    if (!hasSignal) return null;
    const sorted = topPowers.filter(Boolean).sort();
    const last = sorted.length - 1;
    // Use the lower quartile to estimate the floor even with many occupied frequencies.
    return {noiseFloor: sorted[Math.floor(last / 4)] - HISTORY_POWER_OFFSET, peak: sorted[last] - HISTORY_POWER_OFFSET};
  }

  function canShiftForward(shift, previousEntry) {
    const {entry, get, reviewing} = current;
    if (shift === 1) return reviewing || followsCapture(entry, previousEntry);
    if (!reviewing || shift < 2 || shift > strip.height || shift >= canvas.height) return false;
    for (let row = 1; row < shift; row++) {
      if (!get(entry.id - row)) return false;
    }
    return true;
  }

  function paintTop(count) {
    const {entry, get, low, high, leg} = current;
    colorRow(topPowers);
    for (let row = 1; row < count; row++) {
      const id = entry.id - row;
      projectRow(get(id), low, high, leg, scratch, recentDetail.get(id), projections);
      colorRow(scratch, row);
    }
    context.putImageData(strip, 0, 0, 0, 0, width, count);
  }

  function showCapture(entry, get, load, firstId, {low, high, leg}, reviewing, levels) {
    archive = null;
    archiveSurface = null;
    const previous = current;
    current = {entry, get, load, firstId, low, high, leg, reviewing, levels};
    const sameView = previous?.low === low && previous.high === high && previous.leg === leg
      && previous.reviewing === reviewing;
    if (!sameView) projections.clear();
    const expiredRows = entry && firstId > previous?.firstId && entry.id - firstId < canvas.height;
    if (sameView && previous.entry === entry && previous.levels === levels && !expiredRows) return false;

    if (entry) {
      if (levels) rememberDetail(entry, low, high, leg, levels);
      projectRow(entry, low, high, leg, topPowers, recentDetail.get(entry.id), projections);
    }
    const {height} = canvas;
    const shift = entry && previous?.entry ? entry.id - previous.entry.id : 0;
    const forward = canShiftForward(shift, previous?.entry);
    const backward = reviewing && shift < 0 && -shift < height;
    if (sameView && !expiredRows && (forward || backward)) {
      if (height > Math.abs(shift)) {
        context.save();
        context.globalCompositeOperation = 'copy';
        context.drawImage(canvas, 0, Math.max(0, -shift), width, height - Math.abs(shift),
          0, Math.max(0, shift), width, height - Math.abs(shift));
        context.restore();
      }
      paintTop(forward ? shift : 1);
      if (backward) repaint(Math.min(entry.id, Math.max(previous.entry.id - height, painting?.id ?? 0)), false);
    } else {
      repaint();
    }
    updateSignalAvailability(Boolean(entry && topPowers.some(Boolean)));
    return hasSignal;
  }

  return {resize, setLimits, showCapture, showArchive, signalLevels, stopPainting};
}
