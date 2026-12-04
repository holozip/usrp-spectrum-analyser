import {expect, test} from '@playwright/test';

const airband = [117975000, 137000000];
const carriers = [125000000, 125008333];
const tones = [650, 1350];

function stopBand(request) {
  return request.post('/api/band-monitor', {
    data: 'null', headers: {'Content-Type': 'application/json'},
  });
}

async function selectMonitor(page) {
  await page.getByRole('button', {name: 'Channel', exact: true}).click();
  const panel = page.getByRole('complementary', {name: 'Channel controls'});
  await panel.getByLabel('Demodulator').selectOption({label: 'Air Band Monitor'});
  return panel;
}

function tonePower(wav, frequency) {
  const sampleRate = wav.readUInt32LE(24);
  let real = 0;
  let imaginary = 0;
  for (let byte = 44; byte < wav.length; byte += 2) {
    const phase = 2 * Math.PI * frequency * ((byte - 44) / 2) / sampleRate;
    const sample = wav.readInt16LE(byte);
    real += sample * Math.cos(phase);
    imaginary += sample * Math.sin(phase);
  }
  return real ** 2 + imaginary ** 2;
}

test('the Air Band Monitor channel records overlapping demo AM and replays each carrier independently', async ({page, request}) => {
  await stopBand(request);
  await request.post('/api/listen', {data: {stop: 'full'}});
  try {
    const focused = [124800000, 125200000];
    expect((await request.post('/api/focus', {data: focused})).ok()).toBe(true);
    await expect.poll(async () => (await (await request.get('/api/listen')).json()).capture?.focus).toEqual(focused);
    expect((await request.post('/api/listen', {data: {mode: 'am', frequency_hz: 125010000}})).ok()).toBe(true);
    await page.goto('/');
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    await panel.getByLabel('Demodulator').selectOption({label: 'Air Band Monitor'});
    await expect(panel.getByLabel('Passband')).toHaveValue('117.975–137 MHz · 19.025 MHz wide · AM');
    await expect(panel.getByRole('button', {name: 'Start Air Band Monitor'})).toHaveCount(0);
    await expect(panel.getByText('Monitoring simulated airband')).toBeVisible({timeout: 10000});

    expect((await request.post('/api/focus', {data: focused})).ok()).toBe(true);
    const channel = await (await request.get('/api/listen')).json();
    expect(channel.settings).toMatchObject({mode: 'air_band_monitor', frequency_hz: 127487500, filter_hz: 19025000});
    expect(channel.applied_revision).toBe(channel.revision);
    const state = await (await request.get('/api/sweep')).json();
    expect(state.focus).toEqual(focused);
    expect(state.capture_focus).toEqual(airband);
    expect((await request.post('/api/listen/channels', {
      data: {mode: 'am', frequency_hz: carriers[0], filter_hz: 6200},
    })).ok()).toBe(true);
    const tabs = panel.getByRole('tablist', {name: 'Tuned channels'});
    const amTab = tabs.getByRole('tab', {name: '125 MHz · AM'});
    await amTab.click();
    const am = panel.getByRole('tabpanel', {name: '125 MHz · AM'});
    await expect(am).toContainText('Running');

    await tabs.getByRole('tab', {name: 'Air Band Monitor'}).click();
    await expect(panel.getByText('2 recordings', {exact: true})).toBeVisible({timeout: 10000});
    await panel.getByRole('button', {name: 'Stop Air Band Monitor'}).click();
    await expect(tabs.getByRole('tab', {name: 'Air Band Monitor'})).toHaveCount(0);
    const after = await (await request.get('/api/listen')).json();
    expect(after.settings).toBe(null);
    expect(after.channels[0].settings.mode).toBe('am');
    await am.getByRole('button', {name: 'Stop channel'}).click();
    await expect(amTab).toHaveCount(0);

    const {transmissions} = await (await request.get('/api/band-monitor')).json();
    const [first, second] = [...transmissions].reverse();
    expect([first.frequency_hz, second.frequency_hz]).toEqual(carriers);
    expect(Date.parse(second.started_at)).toBeLessThan(Date.parse(first.ended_at));
    expect(Date.parse(first.started_at)).toBeLessThan(Date.parse(second.started_at));
    expect(transmissions.every(clip => !clip.incomplete && clip.duration_seconds > 1)).toBe(true);

    await page.reload();
    await selectMonitor(page);
    await panel.getByRole('button', {name: 'Open airband output', exact: true}).click();
    const output = page.getByRole('region', {name: 'Output', exact: true});
    const results = output.getByRole('region', {name: 'Output results'});
    const reader = output.getByRole('region', {name: 'Reading pane'});
    const player = page.getByRole('group', {name: 'Airband playback'}).locator('audio');
    await expect(results.getByRole('listitem')).toHaveCount(2);
    await expect(results.getByRole('listitem').first()).toContainText('125.010');
    for (const [index, clip] of [first, second].entries()) {
      const url = '/api/band-monitor/audio/' + clip.id + '.wav';
      const response = await request.get(url);
      expect(response.headers()['content-type']).toBe('audio/wav');
      const wav = await response.body();
      expect(wav.toString('ascii', 0, 4)).toBe('RIFF');
      expect(wav.readUInt16LE(22)).toBe(1);
      expect(tonePower(wav, tones[index])).toBeGreaterThan(100 * tonePower(wav, tones[1 - index]));
      await output.getByLabel('Channel', {exact: true}).selectOption((clip.channel_hz / 1e6).toFixed(3));
      await expect(results.getByRole('listitem')).toHaveCount(1);
      await expect(reader.getByText('RF carrier ' + (clip.frequency_hz / 1e6).toFixed(5) + ' MHz')).toBeVisible();
      await reader.getByRole('button', {name: 'Play recording'}).click();
      await expect(player).toHaveAttribute('src', url);
      await expect.poll(() => player.evaluate(audio => audio.currentTime)).toBeGreaterThan(0.1);
    }
  } finally {
    await stopBand(request);
    await request.post('/api/listen', {data: {stop: 'full'}});
  }
});

test('the monitored range follows the viewport and live state with the panel closed', async ({page, request}) => {
  await stopBand(request);
  await request.post('/api/listen', {data: {stop: 'full'}});
  try {
    await page.goto('/');
    const label = page.locator('#band-monitor-range-label');
    const waterfall = page.locator('#waterfall-rows');
    const marker = waterfall.locator('.band-monitor-waterfall-range');
    const plot = page.locator('#plot');
    await expect(label).toHaveCount(0);

    await page.getByRole('button', {name: 'Channel', exact: true}).click();
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    await panel.getByRole('button', {name: 'Add channel', exact: true}).click();
    const editor = panel.getByRole('form', {name: 'New channel'});
    await editor.getByLabel('Demodulator').selectOption({label: 'Air Band Monitor'});
    await editor.getByRole('button', {name: 'Start channel'}).click();
    await expect(panel.getByText('Monitoring simulated airband')).toBeVisible();
    await panel.getByRole('button', {name: 'Close channel controls'}).click();
    await expect(label).toContainText('117.975–137 MHz');
    await expect(marker).toHaveAttribute('data-start-edge', 'true');
    await expect(marker).toHaveAttribute('data-end-edge', 'true');
    await expect(marker).toHaveAttribute('data-pending', 'false');
    await expect(plot).toHaveAttribute('aria-describedby', /band-monitor-range-label/);

    await plot.press('ArrowRight');
    await expect(marker).toHaveAttribute('data-start-edge', 'false');
    await expect(marker).toHaveAttribute('data-end-edge', 'true');
    await expect.poll(async () => (await marker.boundingBox()).width / (await waterfall.boundingBox()).width)
      .toBeCloseTo(0.9, 2);
    await expect.poll(() => waterfall.locator('canvas').evaluate(canvas =>
      canvas.getContext('2d').getImageData(canvas.width / 2, 0, 1, 1).data[3])).toBe(255);
    await page.getByRole('button', {name: 'Freeze trace'}).click();
    await plot.press('Home');
    await expect(marker).toHaveAttribute('data-start-edge', 'true');
    await expect.poll(async () => (await marker.boundingBox()).width / (await waterfall.boundingBox()).width)
      .toBeLessThan(0.01);
    await expect(label).toBeVisible();

    const bounds = await plot.boundingBox();
    const y = bounds.y + bounds.height * 0.65;
    await page.keyboard.down('Shift');
    await page.mouse.move(bounds.x + bounds.width * 0.4, y);
    await page.mouse.down();
    await page.mouse.move(bounds.x + bounds.width * 0.6, y, {steps: 4});
    await page.mouse.up();
    await page.keyboard.up('Shift');
    await expect(label).toHaveCount(0);
    await expect(marker).toHaveCount(0);

    await plot.press('Home');
    await expect(label).toBeVisible();
    await stopBand(request);
    await expect(label).toHaveCount(0);
    await expect(marker).toHaveCount(0);
  } finally {
    await stopBand(request);
    await request.post('/api/listen', {data: {stop: 'full'}});
  }
});

test('live markers replay the latest clip and autoplay stacks overlapping transmissions', async ({page, request}) => {
  await stopBand(request);
  await request.post('/api/listen', {data: {stop: 'full'}});
  const initial = await (await request.get('/api/band-monitor')).json();
  await page.route('**/api/band-monitor', async route => {
    if (route.request().method() !== 'GET') return route.continue();
    const response = await route.fetch();
    const timeline = await response.json();
    // The two demo signals carry tones, so supply one speech result to exercise rendering.
    timeline.transmissions = timeline.transmissions.map(clip =>
      clip.sequence > initial.revision && clip.frequency_hz === carriers[0]
        ? {...clip, transcript: 'Cleared to land runway two seven.', transcript_status: 'uncertain'} : clip);
    await route.fulfill({response, json: timeline});
  });
  await page.addInitScript(() => {
    window.bandPlaybackEvents = [];
    for (const type of ['playing', 'ended']) {
      document.addEventListener(type, event => {
        const url = event.target.getAttribute?.('src');
        if (url?.startsWith('/api/band-monitor/audio/')) window.bandPlaybackEvents.push({type, url});
      }, true);
    }
  });
  try {
    await page.goto('/');
    const panel = await selectMonitor(page);
    const autoplay = panel.getByRole('button', {name: 'Autoplay'});
    await autoplay.click();
    await expect(autoplay).toHaveAttribute('aria-pressed', 'true');
    await panel.getByRole('button', {name: 'Start Air Band Monitor'}).click();
    await panel.getByRole('button', {name: 'Close channel controls'}).click();

    const recording = page.locator('.band-frequency-line[data-recording="true"]');
    await expect(recording).toHaveCount(2, {timeout: 8000});
    const playing = page.locator('.band-playing-label');
    await expect(playing).toHaveAttribute('data-frequency-hz', String(carriers[0]));
    await expect(playing).toHaveAttribute('data-frequency-hz', String(carriers[1]));
    await expect(playing).toHaveCount(0);

    const timeline = await (await request.get('/api/band-monitor')).json();
    const fresh = timeline.transmissions.filter(clip => clip.sequence > initial.revision)
      .sort((a, b) => a.sequence - b.sequence);
    expect(fresh.map(clip => clip.frequency_hz)).toEqual(carriers);
    const urls = fresh.map(clip => '/api/band-monitor/audio/' + clip.id + '.wav');
    expect(await page.evaluate(() => window.bandPlaybackEvents)).toEqual(
      urls.map(url => url + '?normalize=1').flatMap(url => [{type: 'playing', url}, {type: 'ended', url}]));

    const controls = page.getByRole('group', {name: 'Airband playback'});
    const player = controls.locator('audio');
    const previous = controls.getByRole('button', {name: 'Previous clip'});
    const skip = controls.getByRole('button', {name: 'Skip clip'});
    await previous.click();
    await expect(player).toHaveAttribute('src', urls[0] + '?normalize=1');
    await skip.click();
    await expect(player).toHaveAttribute('src', urls[1] + '?normalize=1');
    await expect(playing).toHaveAttribute('data-frequency-hz', String(carriers[1]));

    // Revisiting the previous clip queues an interrupted autoplay recording.
    // Skip advances to that clip once and then stops promptly at the end of the queue.
    await previous.click();
    await expect(player).toHaveAttribute('src', urls[0] + '?normalize=1');
    await skip.click();
    await expect(player).toHaveAttribute('src', urls[1] + '?normalize=1');
    await skip.click();
    await expect.poll(() => player.evaluate(audio => audio.paused)).toBe(true);
    await expect(playing).toHaveCount(0);

    await page.getByRole('button', {name: '2 monitored frequencies'}).click();
    await page.getByRole('button', {name: 'Replay latest clip at 125.00000 MHz'}).click();
    await expect(panel).toBeVisible();
    await expect(player).toHaveAttribute('src', urls[0]);
    await expect(playing).toHaveAttribute('data-frequency-hz', String(carriers[0]));
    await player.evaluate(audio => audio.pause());
    await expect(playing).toHaveCount(0);
    await panel.getByRole('button', {name: 'Open airband output'}).click();
    const output = page.getByRole('region', {name: 'Output', exact: true});
    await output.getByLabel('Channel', {exact: true}).selectOption('125.005');
    const reader = output.getByRole('region', {name: 'Reading pane'});
    const transcript = reader.getByText('Cleared to land runway two seven.', {exact: true});
    await expect(transcript).toBeVisible();
    await expect(reader.getByText('Low-confidence transcript', {exact: true})).toBeVisible();
    await expect(player).toHaveAttribute('src', urls[0]);
    await page.getByRole('tab', {name: 'Channel'}).click();
    await expect(panel).toBeVisible();

    const clear = panel.getByRole('button', {name: 'Clear timeline'});
    page.once('dialog', dialog => dialog.dismiss());
    await clear.click();
    await expect(panel.getByText(/\d recordings/)).toBeVisible();
    await player.evaluate(audio => audio.play());
    await expect(playing).toHaveAttribute('data-frequency-hz', String(carriers[0]));
    page.once('dialog', dialog => dialog.accept());
    await clear.click();
    await expect(panel.getByText('No transmissions recorded yet.')).toBeVisible();
    await expect(player).toBeHidden();
    await expect(playing).toHaveCount(0);
    await expect(page.locator('.band-frequency-pin')).toHaveCount(0);
    await expect(autoplay).toHaveAttribute('aria-pressed', 'true');
    expect((await request.get(urls[0])).status()).toBe(404);
    expect((await (await request.get('/api/sweep')).json()).band_monitor.receiving).toBe(true);
  } finally {
    await stopBand(request);
    await request.post('/api/listen', {data: {stop: 'full'}});
  }
});

test('Full spectrum stops a legacy Air Band Monitor session with no tuned channels', async ({page, request}) => {
  await request.post('/api/listen', {data: {stop: 'full'}});
  try {
    const result = await request.post('/api/band-monitor', {data: {preset: 'civil-vhf-airband'}});
    expect((await result.json()).enabled).toBe(true);
    expect(await (await request.get('/api/listen')).json()).toMatchObject({settings: null, channels: []});
    await page.goto('/');
    await page.getByRole('button', {name: 'Full spectrum'}).click();
    await expect.poll(async () => (await request.get('/api/sweep')).json()).toMatchObject({
      band_monitor: {enabled: false}, focus: null, capture_focus: null,
    });
  } finally {
    await stopBand(request);
    await request.post('/api/listen', {data: {stop: 'full'}});
  }
});
