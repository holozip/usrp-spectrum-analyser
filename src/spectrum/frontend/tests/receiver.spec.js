import {expect, test} from '@playwright/test';

// A browser-only fixture for the live API. The real demo cannot expose hardware controls.
async function mockReceiver(page, overrides = {}) {
  const state = {
    ready: true, focus: null, gain: 35, averages: 8, imageRequested: false,
    leg: 'A', continuous: false, offline: false, fail: null, receiverError: null,
    ...overrides,
  };
  const writes = [];
  const packets = new Map();
  let number = 0;

  await page.route('**/api/**', async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() === 'POST') {
      const setting = {'/api/focus': 'focus', '/api/antenna': 'antenna', '/api/gain': 'gain', '/api/averages': 'averages',
        '/api/image-reject': 'imageRequested'}[path];
      const value = request.postDataJSON();
      writes.push({setting, value});
      if (state.fail === setting) {
        state.fail = null;
        return route.fulfill({status: 503});
      }
      if (setting === 'focus' && state.holdFocus) await state.holdFocus;
      state[setting] = value;
      return route.fulfill({json: value});
    }
    if (path === '/api/gain-stages') {
      return route.fulfill({json: Array.from({length: 77}, (_, gain) => [2, 4, 1, gain % 20])});
    }
    if (path === '/api/sweep') {
      if (state.offline) return route.fulfill({status: 503});
      const peaks = Boolean(state.focus);
      const imageLeg = state.imageRequested && !state.continuous ? state.leg : null;
      const imageSet = imageLeg === 'C';
      const [low, high] = state.captureRange ?? state.focus ?? [70e6, 6e9];
      const power = {A: -70, B: -60, C: -50}[imageLeg] ?? -65;
      const trace = state.ready ? (state.trace ?? Array(32).fill(power)) : [];
      const waterfallTrace = state.ready ? state.waterfallTrace?.() : null;
      if (state.ready) {
        number++;
        const powers = [power];
        if (peaks) powers.push(power + 5);
        if (imageSet) {
          powers.push(-70, -70);
          if (peaks) powers.push(-65);
          powers.push(-60);
          if (peaks) powers.push(-55);
        }
        if (waterfallTrace) powers.push(waterfallTrace);
        const packet = Buffer.alloc(powers.length * trace.length * 4);
        for (const [index, level] of powers.entries()) {
          for (let bin = 0; bin < trace.length; bin++) {
            const value = index === 0 ? trace[bin] : Array.isArray(level) ? level[bin] : level;
            packet.writeFloatLE(value ?? -Infinity, (index * trace.length + bin) * 4);
          }
        }
        packets.set(number, packet);
      }
      return route.fulfill({json: {
        demo: false, fpga: true, number, progress: state.ready ? 1 : 0.2, trace,
        error: state.receiverError, focus: state.focus, capture_focus: state.focus,
        low, high, detail_count: trace.length, peaks, seconds: 0.08, hops: 5,
        gain_table: 'unified', gain: state.gain, requested_gain: state.gain,
        rx_overload: state.overload,
        antenna_options: state.antennaOptions, requested_antenna: state.antenna,
        antenna: state.captureAntenna ?? state.antenna, antenna_error: state.antennaError,
        fft_averages: state.averages, requested_averages: state.averages,
        image_reject_available: true, image_reject_requested: state.imageRequested, image_leg: imageLeg,
        image_set: imageSet, continuous: state.continuous, waterfall_peaks: Boolean(waterfallTrace),
        rate_hz: state.rate ?? 14e6, fft_size: 32768, gaps: 2,
        fixed_tuning_spans_hz: state.fixedSpans, full_window: state.fullWindow, listen: state.listen,
      }});
    }
    if (path.startsWith('/api/detail/')) {
      const packet = packets.get(Number(path.split('/').at(-1)));
      return route.fulfill({body: packet, contentType: 'application/octet-stream'});
    }
    return route.fulfill({status: 404});
  });

  return {state, writes};
}

test('RX overload shows live hardware warnings while the trace is frozen', async ({page}) => {
  const {state} = await mockReceiver(page, {overload: null});
  await page.goto('/');
  const status = page.locator('#rx-overload');
  await expect(status).toHaveText('Overload status unavailable');
  state.overload = 0;
  await expect(status).toHaveText('No RX overload detected');
  await page.getByRole('button', {name: 'Freeze trace'}).click();
  state.overload = 0x02;
  await expect(status).toHaveText('RX level warning · ADC');
  state.overload = 0x15;
  await expect(status).toHaveText('RX overload · front end, ADC, digital');
  state.offline = true;
  await expect(status).toHaveText('Overload status unavailable');
});

test('the RX antenna selector requests one of four inputs and waits for its capture', async ({page}) => {
  const antennaOptions = ['A:TX/RX', 'A:RX2', 'B:TX/RX', 'B:RX2'];
  const {state, writes} = await mockReceiver(page, {antennaOptions, antenna: 'A:TX/RX', captureAntenna: 'A:TX/RX'});
  await page.goto('/');
  const antenna = page.getByRole('combobox', {name: 'RX antenna'});
  const detail = page.locator('#detail');
  await expect(antenna.locator('option')).toHaveCount(4);
  await expect(antenna).toHaveValue('A:TX/RX');
  await antenna.selectOption('B:RX2');
  await expect(detail).toHaveText('Switching RX antenna…');
  expect(writes).toEqual([{setting: 'antenna', value: 'B:RX2'}]);
  state.captureAntenna = 'B:RX2';
  await expect(detail).toContainText('RF B · RX2');

  state.fail = 'antenna';
  await antenna.selectOption('A:RX2');
  await expect(detail).toContainText('Could not change RX antenna.');
  await expect(antenna).toHaveValue('B:RX2');
});

test('live gain previews unified stages and FFT averages preserve invalid or failed edits', async ({page}) => {
  const {state, writes} = await mockReceiver(page);
  await page.goto('/');
  const gain = page.getByRole('slider', {name: /RX gain/});
  const averages = page.getByRole('spinbutton', {name: 'FFT averages'});
  await expect(page.locator('#gain-stages')).toContainText('LPF 15 (15 dB)');

  await gain.focus();
  await page.keyboard.down('ArrowRight');
  await expect(page.locator('#gain-value')).toHaveText('36 dB');
  await expect(page.locator('#gain-stages')).toContainText('LPF 16 (16 dB)');
  expect(writes).toEqual([]);
  await page.keyboard.up('ArrowRight');
  await expect.poll(() => state.gain).toBe(36);

  await averages.fill('33');
  await averages.press('Enter');
  await expect(averages).toHaveValue('33');
  await expect(averages).toHaveAttribute('aria-invalid', 'true');
  await expect(page.getByText('Enter a whole number from 1 to 32 for FFT averages.')).toBeVisible();
  expect(writes).toEqual([{setting: 'gain', value: 36}]);

  state.fail = 'averages';
  await averages.fill('16');
  await averages.press('Enter');
  await expect(page.getByText('Could not change FFT averages.', {exact: false})).toBeVisible();
  await expect(averages).toHaveValue('16');
  expect(state.averages).toBe(8);

  await averages.press('Enter');
  await expect(page.locator('#detail')).toContainText('16 averages');
  await expect(averages).toHaveValue('16');
  expect(writes).toEqual([
    {setting: 'gain', value: 36}, {setting: 'averages', value: 16}, {setting: 'averages', value: 16},
  ]);

  const slider = await gain.boundingBox();
  await page.mouse.move(slider.x + slider.width * 0.7, slider.y + slider.height / 2);
  await page.mouse.down();
  await page.mouse.move(slider.x + slider.width * 0.8, slider.y + slider.height + 18, {steps: 4});
  expect(writes).toHaveLength(3);
  await page.mouse.up();
  await expect.poll(() => state.gain).toBeGreaterThan(36);
  expect(writes).toHaveLength(4);
});

test('waterfall auto range fits both sliders to the displayed floor and peak', async ({page}) => {
  const {state, writes} = await mockReceiver(page, {ready: false});
  await page.goto('/');
  const autoRange = page.getByRole('button', {name: 'Auto range'});
  await expect(autoRange).toHaveAttribute('aria-pressed', 'false');
  await expect(autoRange).toBeDisabled();

  state.trace = [null, -149, ...Array(8).fill(-99), ...Array(21).fill(-60), -24];
  state.ready = true;
  await expect(autoRange).toBeEnabled();
  const freeze = page.getByRole('button', {name: 'Freeze trace'});
  await freeze.click();
  const waterfall = page.locator('#waterfall');
  const before = await waterfall.evaluate(canvas => canvas.toDataURL());

  await autoRange.press('Enter');
  await expect(autoRange).toHaveAttribute('aria-pressed', 'true');
  const lower = page.getByRole('slider', {name: 'Waterfall lower level'});
  const upper = page.getByRole('slider', {name: 'Waterfall upper level'});
  await expect(lower).toHaveValue('-102');
  await expect(upper).toHaveValue('-21');
  expect(await waterfall.evaluate(canvas => canvas.toDataURL())).not.toBe(before);

  await lower.press('ArrowRight');
  await expect(lower).toHaveValue('-101');
  await expect(autoRange).toHaveAttribute('aria-pressed', 'false');
  expect(writes).toEqual([]);
});

test('a burst appears on one waterfall row with the peak-hold trace hidden', async ({page}) => {
  const quiet = Array(32).fill(-100);
  const burst = [...quiet];
  burst[16] = -30;
  let nextRow = quiet;
  await mockReceiver(page, {
    focus: [130e6, 132e6], continuous: true, trace: quiet,
    waterfallTrace() {
      const row = nextRow;
      nextRow = quiet;
      return row;
    },
  });
  await page.goto('/');
  const peakHold = page.getByRole('button', {name: 'Peak hold'});
  await peakHold.click();
  await expect(peakHold).toHaveAttribute('aria-pressed', 'false');
  nextRow = burst;

  const waterfall = page.locator('#waterfall');
  await expect.poll(() => waterfall.evaluate(canvas => {
    const pixels = canvas.getContext('2d').getImageData(canvas.width * 33 / 64, 0, 1, canvas.height).data;
    const brightRows = [];
    for (let row = 0; row < canvas.height; row++) {
      if (pixels[4 * row] > 225) brightRows.push(row);
    }
    return brightRows.length === 1 && brightRows[0] > 0;
  })).toBe(true);
});

test('display history keeps collecting while paused and reviews both plots across a retune', async ({page}) => {
  const initialFocus = [130e6, 132e6];
  const nextFocus = [150e6, 152e6];
  const {state, writes} = await mockReceiver(page, {
    focus: initialFocus, continuous: true, trace: Array(32).fill(-100),
  });
  await page.goto('/');
  const history = page.getByRole('slider', {name: 'Display history'});
  const freeze = page.getByRole('button', {name: 'Freeze trace'});
  const plot = page.locator('#plot');
  const waterfall = page.locator('#waterfall');
  const topPixel = () => waterfall.evaluate(canvas => Array.from(canvas.getContext('2d')
    .getImageData(canvas.width / 2, 0, 1, 1).data));
  await expect(history).toBeEnabled();
  await freeze.click();
  const pausedAt = await history.inputValue();
  const pausedTrace = await plot.evaluate(canvas => canvas.toDataURL());
  const pausedPixel = await topPixel();
  expect(pausedPixel[3]).toBe(255);

  state.focus = nextFocus;
  state.trace = Array(32).fill(-25);
  await expect.poll(async () => Number(await history.getAttribute('max'))).toBeGreaterThan(Number(pausedAt));
  await expect(history).toHaveValue(pausedAt);
  expect(await plot.evaluate(canvas => canvas.toDataURL())).toBe(pausedTrace);
  expect(await topPixel()).toEqual(pausedPixel);

  await expect(async () => {
    await history.press('End');
    await expect(plot).toHaveAttribute('aria-label', /150.0000 MHz to 152.0000 MHz/, {timeout: 500});
  }).toPass({timeout: 4000});
  expect(await topPixel()).not.toEqual(pausedPixel);
  expect((await topPixel())[3]).toBe(255);
  await expect(freeze).toHaveAttribute('aria-pressed', 'true');

  await history.press('Home');
  await expect(plot).toHaveAttribute('aria-label', /130.0000 MHz to 132.0000 MHz/);
  expect(await topPixel()).toEqual(pausedPixel);
  const oldest = await history.inputValue();
  await waterfall.press('ArrowUp');
  await expect.poll(async () => Number(await history.inputValue())).toBeGreaterThan(Number(oldest));
  await waterfall.hover();
  await page.mouse.wheel(0, 120);
  await expect(history).toHaveValue(oldest);
  await plot.press('+');
  await expect(plot).not.toHaveAttribute('aria-label', /130.0000 MHz to 132.0000 MHz/);
  expect(writes).toEqual([]);

  await freeze.click();
  await expect(history).toHaveAttribute('aria-valuetext', /^Live/);
  await expect(plot).toHaveAttribute('aria-label', /130.0000 MHz to 132.0000 MHz/);
});

test('view-only zoom keeps the wide capture and preserves the frequency window while scrubbing', async ({page}) => {
  const {state, writes} = await mockReceiver(page, {
    focus: [100e6, 156e6], continuous: true, rate: 56e6, trace: Array(2048).fill(-75),
  });
  await page.goto('/');
  const viewOnly = page.getByRole('button', {name: 'View only'});
  const plot = page.locator('#plot');
  const timeline = page.getByRole('slider', {name: 'Display history'});
  const capturedBand = page.getByRole('button', {name: 'Captured band'});
  await expect(timeline).toBeEnabled();
  await viewOnly.click();
  await expect(viewOnly).toHaveAttribute('aria-pressed', 'true');
  await plot.press('+');
  await expect(plot).toHaveAttribute('aria-label', /103.0 MHz to 153.0 MHz/);
  await expect(page.locator('#detail')).toContainText('50 MHz view · 56 MS/s capture');
  await expect.poll(() => page.locator('#waterfall').evaluate(canvas => canvas.getContext('2d')
    .getImageData(canvas.width / 2, 0, 1, 1).data[3])).toBe(255);
  await plot.press('-');
  await expect(capturedBand).toBeDisabled();
  await plot.press('+');

  await timeline.press('Home');
  await expect(timeline).toHaveAttribute('aria-valuetext', /^Paused/);
  await expect(plot).toHaveAttribute('aria-label', /103.0 MHz to 153.0 MHz/);
  const oldest = await timeline.inputValue();
  await timeline.press('ArrowRight');
  await expect.poll(() => timeline.inputValue()).not.toBe(oldest);
  await expect(plot).toHaveAttribute('aria-label', /103.0 MHz to 153.0 MHz/);
  await capturedBand.click();
  await expect(plot).toHaveAttribute('aria-label', /100.0 MHz to 156.0 MHz/);
  await expect(capturedBand).toBeDisabled();
  expect(state.focus).toEqual([100e6, 156e6]);
  expect(writes).toEqual([]);
});

test('the zoomed waterfall separates nearby peaks in current and older rows', async ({page}) => {
  const trace = Array(16_384).fill(-104);
  const peaks = [...trace];
  // Both peaks occupy the same bin in the browser's 2,048-bin overview.
  peaks[8192] = -27;
  peaks[8196] = -30;
  const {writes} = await mockReceiver(page, {
    focus: [100e6, 156e6], continuous: true, rate: 56e6, trace, waterfallTrace: () => peaks,
  });
  await page.goto('/');
  const plot = page.locator('#plot');
  const waterfall = page.locator('#waterfall');
  await expect.poll(() => waterfall.evaluate(canvas => canvas.getContext('2d')
    .getImageData(canvas.width / 2, 5, 1, 1).data[3])).toBe(255);
  await page.getByRole('button', {name: 'View only'}).click();
  const box = await plot.boundingBox();
  for (let zoom = 0; zoom < 3; zoom++) {
    const y = box.y + box.height * 0.7;
    await page.keyboard.down('Shift');
    await page.mouse.move(box.x + 58 + (box.width - 78) * 0.45, y);
    await page.mouse.down();
    await page.mouse.move(box.x + 58 + (box.width - 78) * 0.55, y);
    await page.mouse.up();
    await page.keyboard.up('Shift');
  }
  const brightRuns = row => waterfall.evaluate((canvas, index) => {
    const pixels = canvas.getContext('2d').getImageData(0, index, canvas.width, 1).data;
    let runs = 0;
    for (let offset = 0; offset < pixels.length; offset += 4) {
      if (pixels[offset] > 225 && (offset === 0 || pixels[offset - 4] <= 225)) runs++;
    }
    return runs;
  }, row);
  await expect.poll(() => brightRuns(0)).toBe(2);
  await expect.poll(() => brightRuns(5)).toBe(2);
  await page.getByRole('button', {name: 'Freeze trace'}).click();
  expect(await brightRuns(0)).toBe(2);
  expect(await brightRuns(5)).toBe(2);
  expect(writes).toEqual([]);
});

test('cold history loads the selected block first and streams older visible waterfall rows', async ({page}) => {
  await page.addInitScript(() => {
    const {put, get} = IDBObjectStore.prototype;
    window.historyStorage = {writes: [], reads: []};
    IDBObjectStore.prototype.put = function (value, ...args) {
      if (this.name === 'blocks') this.transaction.addEventListener('complete', () => {
        window.historyStorage.writes.push({number: value.number, elapsed: value.entries.at(-1).elapsed});
      });
      return put.call(this, value, ...args);
    };
    IDBObjectStore.prototype.get = function (key) {
      if (this.name === 'blocks') window.historyStorage.reads.push(key[1]);
      return get.call(this, key);
    };
  });
  await mockReceiver(page, {focus: [130e6, 132e6], continuous: true});
  await page.goto('/');
  const timeline = page.getByRole('slider', {name: 'Display history'});
  const waterfall = page.locator('#waterfall');
  const storage = () => page.evaluate(() => window.historyStorage);
  await expect.poll(async () => (await storage()).writes.length, {timeout: 23_000}).toBeGreaterThanOrEqual(11);
  const recorded = await storage();
  expect(recorded.reads).toEqual([]);
  await timeline.evaluate((slider, elapsed) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(slider, elapsed);
    slider.dispatchEvent(new Event('input', {bubbles: true}));
  }, String(recorded.writes[2].elapsed));

  await expect(timeline).toHaveValue(String(recorded.writes[2].elapsed));
  await expect(timeline).toHaveAttribute('aria-valuetext', /^Paused/);
  await expect.poll(() => waterfall.evaluate(canvas => canvas.getContext('2d')
    .getImageData(canvas.width / 2, 48, 1, 1).data[3])).toBe(255);
  const {reads} = await storage();
  expect(reads[0]).toBe(2);
  expect(reads).toContain(1);
  expect(reads.every(number => number <= 2)).toBe(true);

  await page.getByRole('button', {name: 'Freeze trace'}).click();
  await expect(timeline).toHaveAttribute('aria-valuetext', /^Live/);
});

test('waterfall auto range refits after scrolling and channel retuning while enabled', async ({page}) => {
  const focus = [130e6, 132.7e6];
  const {state, writes} = await mockReceiver(page, {
    focus, continuous: true, fixedSpans: [2e6, 2.6e6, 4e6], trace: Array(32).fill(-90),
    listen: {available: true, revision: 1, applied_revision: 1, capture: {focus, window: focus},
      settings: {mode: 'am', frequency_hz: 131350000, filter_hz: 10000, squelch_dbfs: null}},
  });
  await page.route('**/api/listen', async route => {
    const {settings, revision} = route.request().postDataJSON();
    state.listen = {...state.listen, settings, revision: revision + 1, applied_revision: revision + 1};
    state.trace = Array(32).fill(-55);
    await route.fulfill({json: state.listen});
  });
  await page.goto('/');
  const autoRange = page.getByRole('button', {name: 'Auto range'});
  const lower = page.getByRole('slider', {name: 'Waterfall lower level'});
  const upper = page.getByRole('slider', {name: 'Waterfall upper level'});
  await autoRange.click();
  await expect(lower).toHaveValue('-93');
  await expect(upper).toHaveValue('-81');

  const waterfall = page.locator('#waterfall');
  const hold = Promise.withResolvers();
  state.holdFocus = hold.promise;
  try {
    await waterfall.hover();
    await page.mouse.wheel(0, -120);
    await expect.poll(() => writes.length).toBe(1);
    state.trace = Array(32).fill(-70);
    await page.waitForResponse(response => response.url().endsWith('/api/sweep') && response.ok());
    await expect(lower).toHaveValue('-93');
    await expect(autoRange).toBeEnabled();
  } finally {
    hold.resolve();
  }
  await expect(lower).toHaveValue('-73');
  await expect(upper).toHaveValue('-61');
  state.listen.capture = {focus: state.focus, window: state.focus};

  const markers = page.getByRole('group', {name: 'Waterfall channel markers'});
  const marker = markers.getByRole('button', {name: 'Tune 131.35 MHz · AM'});
  await expect(marker).toBeVisible();
  await marker.press('ArrowRight');
  await expect(markers.getByRole('button', {name: 'Tune 131.3501 MHz · AM'})).toBeVisible();
  await expect(lower).toHaveValue('-58');
  await expect(upper).toHaveValue('-46');

  await autoRange.click();
  await expect(autoRange).toHaveAttribute('aria-pressed', 'false');
  state.trace = Array(32).fill(-110);
  await waterfall.press('ArrowRight');
  await expect.poll(() => writes.length).toBe(2);
  await expect(autoRange).toBeEnabled();
  await expect(lower).toHaveValue('-58');
  await expect(upper).toHaveValue('-46');
});

test('image rejection waits for a complete set, switches sources, and yields to continuous capture', async ({page}) => {
  const {state, writes} = await mockReceiver(page, {focus: [100e6, 102e6]});
  await page.goto('/');
  const image = page.getByRole('button', {name: 'Image reject'});
  const source = page.getByRole('combobox', {name: 'Trace and waterfall source'});
  const peak = page.getByRole('button', {name: 'Peak hold'});
  const reading = page.locator('#reading');
  const detail = page.locator('#detail');
  const plot = page.locator('#plot');

  await expect(peak).toBeEnabled();
  state.fail = 'imageRequested';
  await image.click();
  await expect(detail).toContainText('Could not change image rejection.');
  await expect(image).toHaveAttribute('aria-pressed', 'false');

  await image.click();
  await expect(detail).toContainText('Waiting for three sweeps');
  await expect(peak).toBeDisabled();
  await expect(source).toBeHidden();
  state.leg = 'C';
  await expect(source).toBeVisible();
  await expect(detail).toContainText('One result per three sweeps');
  await plot.hover({position: {x: 340, y: 120}});
  await expect(reading).toContainText('MHz');
  await expect(reading).not.toContainText('dBFS');

  for (const label of ['Raw A', 'Raw B', 'Raw C']) {
    await source.selectOption({label});
    await expect(peak).toBeEnabled();
  }
  await expect(page.locator('#peak-key')).toBeVisible();
  await peak.click();
  await expect(page.locator('#peak-key')).toBeHidden();

  state.leg = 'B';
  await page.waitForResponse(response => response.url().endsWith('/api/sweep') && response.ok());
  await expect(source).toHaveValue('C');
  await expect(source).toBeVisible();
  state.continuous = true;
  await expect(source).toBeHidden();
  await expect(page.locator('#state')).toHaveText('B210 FPGA · Continuous capture');
  await expect(detail).toContainText('Fixed tuning');
  await expect(detail).toContainText('RX gaps 2');
  await expect(detail).toContainText('Image rejection available in swept views');
  expect(writes).toEqual([{setting: 'imageRequested', value: true}, {setting: 'imageRequested', value: true}]);
});

test('polling recovers from empty, disconnected and receiver-error states', async ({page}) => {
  const {state} = await mockReceiver(page, {ready: false});
  await page.goto('/');
  const status = page.locator('#state');
  const detail = page.locator('#detail');
  await expect(detail).toHaveText('Waiting for the first sweep');

  state.offline = true;
  await expect(status).toHaveText('Disconnected · Retrying');
  state.offline = false;
  state.receiverError = 'Receiver unavailable';
  await expect(status).toHaveText('B210 FPGA · Retrying');
  await expect(detail).toHaveText('Receiver unavailable');

  state.receiverError = null;
  state.ready = true;
  await expect(detail).toContainText('Full sweep');
  await expect(status).toHaveText('B210 FPGA · Sweeping');
});

test('the capture status distinguishes visible bandwidth from sample rate', async ({page}) => {
  await mockReceiver(page, {
    focus: [116.78e6, 137.02e6], captureRange: [98.9e6, 154.9e6],
    continuous: true, rate: 56e6, fullWindow: true,
  });
  await page.goto('/');
  const detail = page.locator('#detail');
  await expect(detail).toContainText('20.24 MHz view · 56 MS/s capture');
  await expect(detail).not.toContainText('filter edges visible');
});

test('keyboard and wheel zoom use the receiver bandwidth thresholds', async ({page}) => {
  const {writes} = await mockReceiver(page, {
    focus: [130e6, 132.7e6], continuous: true, rate: 56e6 / 6,
    fixedSpans: [1e6, 1.1e6, 1.3e6, 1.6e6, 2e6, 2.6e6, 4e6, 8e6, 56e6],
  });
  await page.goto('/');
  await expect(page.locator('#detail')).toContainText('9.333 MS/s');
  const plot = page.locator('#plot');
  const width = ([low, high]) => high - low;
  await plot.press('+');
  await expect.poll(() => writes.length).toBe(1);
  expect(width(writes[0].value)).toBe(2.6e6);
  await plot.hover();
  await page.mouse.wheel(0, -120);
  await expect.poll(() => writes.length).toBe(2);
  expect(width(writes[1].value)).toBe(2e6);
  await plot.press('-');
  await expect.poll(() => writes.length).toBe(3);
  expect(width(writes[2].value)).toBe(2.6e6);
});

test('focus requests serialize overlapping gestures and recover after a failed update', async ({page}) => {
  const {state, writes} = await mockReceiver(page);
  await page.goto('/');
  const plot = page.locator('#plot');
  await expect(page.locator('#detail')).toContainText('Full sweep');
  const hold = Promise.withResolvers();
  state.holdFocus = hold.promise;
  try {
    await plot.press('+');
    await expect.poll(() => writes.length).toBe(1);
    await plot.press('+');
    await expect(page.locator('#detail')).toContainText('Updating frequency range');
    await page.waitForResponse(response => response.url().endsWith('/api/sweep') && response.ok());
    expect(writes).toHaveLength(1);
  } finally {
    hold.resolve();
  }
  await expect.poll(() => writes.length).toBe(2);
  const first = writes[0].value;
  const second = writes[1].value;
  expect(second[1] - second[0]).toBeLessThan(first[1] - first[0]);
  await expect(page.locator('#detail')).toContainText('Focused sweep');

  state.fail = 'focus';
  const full = page.getByRole('button', {name: 'Full spectrum'});
  await full.click();
  await expect(page.locator('#detail')).toContainText('Could not update the receiver sweep range.');
  await full.click();
  await expect(page.locator('#detail')).toContainText('Full sweep');
});
