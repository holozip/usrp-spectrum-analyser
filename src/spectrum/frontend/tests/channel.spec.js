import {expect, test} from '@playwright/test';

async function stopReceiver(request) {
  const response = await request.post('/api/listen', {data: {stop: 'full'}});
  expect(response.ok()).toBe(true);
}

async function dominantTone(page, channel = 0) {
  return page.evaluate(index => {
    const meter = window.channelTestAnalysers?.[index];
    if (!meter) return 0;
    const bins = new Float32Array(meter.frequencyBinCount);
    meter.getFloatFrequencyData(bins);
    const peak = bins.reduce((best, power, index) => power > bins[best] ? index : best, 0);
    return bins[peak] > -75 ? 48000 * peak / meter.fftSize : 0;
  }, channel);
}

test('pager mode shows POCSAG and FLEX messages and keeps them visible after stopping', async ({page, request}) => {
  const initial = await (await request.get('/api/listen')).json();
  test.skip(!initial.paging_available, 'Run make paging-setup to enable pager mode in the demo receiver');
  await stopReceiver(request);
  const focus = [153300000, 153400000];
  expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
  await expect.poll(async () => (await (await request.get('/api/listen')).json()).capture?.focus).toEqual(focus);

  const messages = [];
  await page.route('**/api/listen/paging', route => messages.length ? route.fulfill({json: {messages}}) : route.continue());
  await page.route('**/api/sweep', async route => {
    const response = await route.fetch();
    const metadata = await response.json();
    metadata.listen.paging_revision = messages.length;
    await route.fulfill({response, json: metadata});
  });

  try {
    await page.goto('/');
    await page.getByRole('button', {name: 'Channel', exact: true}).click();
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    await panel.getByLabel('Demodulator').selectOption('pager');
    await expect(panel.getByLabel('Filter (kHz)')).toHaveValue('20');
    await panel.getByRole('button', {name: 'Start pager decoding'}).click();
    await expect(panel.getByRole('status')).toHaveText('Decoding POCSAG / FLEX');
    expect((await request.get('/api/listen/audio')).status()).toBe(409);
    await panel.getByRole('button', {name: 'Open pager output'}).click();
    const output = page.getByRole('region', {name: 'Output', exact: true});
    await expect(output.getByText('Waiting for pager messages…')).toBeVisible();

    const reception = {received_at: '2026-11-29T10:00:00.000Z', frequency_hz: 153350000};
    const log = output.getByRole('region', {name: 'Output results'});
    const reader = output.getByRole('region', {name: 'Reading pane'});
    const showTones = output.getByRole('checkbox', {name: 'Show tone-only pages'});
    messages.unshift({...reception, id: 1, protocol: 'FLEX', baud: 1600, address: 23456, kind: 'tone_only', text: ''});
    await expect(log.getByText('Only tone-only pages match.', {exact: false})).toBeVisible();
    await expect(showTones).not.toBeChecked();
    await expect(log.getByRole('listitem')).toHaveCount(0);
    messages.unshift({...reception, id: 2, protocol: 'POCSAG', baud: 1200, address: 12344,
      function: 3, kind: 'alpha', text: '<b>POCSAG test</b>'});
    await expect(log.getByText('<b>POCSAG test</b>', {exact: true})).toBeVisible();
    await expect(reader.getByRole('heading', {name: 'Capcode 12344'})).toBeVisible();
    await expect(log.getByRole('listitem')).toHaveCount(1);
    await showTones.check();
    await log.getByRole('button', {name: /Tone only.*FLEX 1600/}).click();
    await expect(reader.getByText('Tone only').first()).toBeVisible();

    const tabs = page.getByRole('tablist', {name: 'Receiver panels'});
    await expect(panel).toBeHidden();
    await tabs.getByRole('tab', {name: 'Channel'}).click();
    await panel.getByRole('button', {name: 'Stop pager decoding'}).click();
    await expect(panel.getByRole('button', {name: 'Start pager decoding'})).toBeVisible();
    await panel.getByLabel('Demodulator').selectOption('am');
    await tabs.getByRole('tab', {name: 'Output'}).click();
    await expect(log.getByRole('listitem')).toHaveCount(2);
    await expect(reader.getByRole('heading', {name: 'Capcode 23456'})).toBeVisible();
    await showTones.uncheck();
    await expect(log.getByRole('listitem')).toHaveCount(1);
    await expect(reader.getByRole('heading', {name: 'Capcode 12344'})).toBeVisible();
  } finally {
    await stopReceiver(request);
  }
});

test('ACARS shows new messages and keeps the log visible after stopping', async ({page, request}) => {
  await stopReceiver(request);
  const focus = [131775000, 131875000];
  expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
  await expect.poll(async () => (await (await request.get('/api/listen')).json()).capture?.focus).toEqual(focus);

  const messages = [];
  await page.route('**/api/listen/acars', route => messages.length ? route.fulfill({json: {messages}}) : route.continue());
  await page.route('**/api/sweep', async route => {
    const response = await route.fetch();
    const metadata = await response.json();
    metadata.listen.acars_revision = messages.length;
    await route.fulfill({response, json: metadata});
  });

  try {
    await page.goto('/');
    await page.getByRole('button', {name: 'Channel', exact: true}).click();
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    await panel.getByLabel('Demodulator').selectOption('acars');
    await expect(panel.getByLabel('Filter (kHz)')).toHaveValue('10');
    await panel.getByRole('button', {name: 'Start ACARS decoding'}).click();
    await expect(panel.getByRole('status')).toHaveText('Decoding ACARS');
    await expect(panel.getByRole('button', {name: 'Play audio'})).toHaveCount(0);
    for (const route of ['audio', 'iq']) {
      expect((await request.get('/api/listen/' + route)).status()).toBe(409);
    }
    await panel.getByRole('button', {name: 'Open ACARS output'}).click();
    const output = page.getByRole('region', {name: 'Output', exact: true});
    const log = output.getByRole('region', {name: 'Output results'});
    const reader = output.getByRole('region', {name: 'Reading pane'});
    await expect(output.getByText('Waiting for ACARS messages…')).toBeVisible();

    messages.unshift({id: 1, received_at: '2026-11-28T15:15:00.000Z', frequency_hz: 131825000,
      aircraft: 'N123AB', label: 'Q0', text: '<b>Test message</b>', more: false});
    await expect(reader.getByText('N123AB', {exact: true})).toBeVisible();
    await expect(reader.getByText('<b>Test message</b>', {exact: true}).first()).toBeVisible();
    await expect(reader.locator('pre')).toBeHidden();
    await reader.getByText('Raw text', {exact: true}).click();
    await expect(reader.locator('pre')).toHaveText('<b>Test message</b>');

    const report = {frequency_hz: 131825000, aircraft: 'N123AB', label: 'H1', mode: '2'};
    messages.unshift({...report, id: 2, received_at: '2026-11-28T15:15:10.000Z', block_id: '5', more: true,
      text: 'F18AAC0861#M1BPOSN53431W001594,TNT,154057,320,RIBEL,154325,ORSUM,M54,21679,1658/RP:DA:EGLL:AA:CYVR:R:09R:F:RIBEL..BOPU'});
    const position = log.getByRole('button', {name: /AC0861/});
    await position.click();
    await expect(reader.getByText('More blocks follow')).toBeVisible();
    await reader.getByText('Raw text', {exact: true}).click();
    await expect(reader.locator('pre')).toHaveCount(1);
    messages.unshift({...report, id: 3, received_at: '2026-11-28T15:15:11.000Z', block_id: '6', more: false,
      text: 'F18BAC0861#M1BT..MERYT6D9C'});
    await expect(position).toHaveCount(1);
    await expect(reader.getByRole('heading', {name: 'Position Report'})).toBeVisible();
    await expect(reader.getByText('RIBEL >> BOPUT >> MERYT')).toBeVisible();
    await expect(reader.getByText('32000 feet')).toBeVisible();
    await expect(reader.getByText('Payload checksum verified')).toBeVisible();
    await expect(reader.getByText('Joined payload')).toBeVisible();
    await expect(reader.locator('pre')).toHaveCount(3);
    await expect(reader.locator('pre').nth(0)).toContainText('RIBEL..BOPUT..MERYT');
    await expect(reader.locator('pre').nth(2)).toHaveText('F18BAC0861#M1BT..MERYT6D9C');
    await expect(reader.getByText('More blocks follow')).toHaveCount(0);

    const wilco = 'L03AAC0857/SOUCAYA.AT1.C-FIUR6312FE8E00ABDD';
    messages.unshift({...report, id: 4, label: 'BA', aircraft: 'C-FIUR',
      received_at: '2026-11-28T15:15:12.000Z', block_id: '7', more: false, text: wilco});
    await log.getByRole('button', {name: /AC0857.*Label BA/}).click();
    await expect(reader.getByRole('heading', {name: 'ACARS message'})).toBeVisible();
    await expect(reader.getByText('Payload checksum verified')).toHaveCount(0);
    await reader.getByText('Raw text', {exact: true}).click();
    await expect(reader.locator('pre')).toHaveText(wilco);

    const avionics = {...report, aircraft: 'C-FIUR'};
    messages.unshift({...avionics, id: 5, received_at: '2026-11-28T15:57:48.000Z', block_id: '8', more: false,
      text: 'F14AAC0857#M1BPOSN53335W001569,TIMPO,155744,340,RIBEL,160118,ASLIB,M57,21876,1310'});
    messages.unshift({...avionics, id: 6, received_at: '2026-11-28T15:58:07.000Z', block_id: '9', more: true,
      text: [
        'O73AAC0857#10BSB016BA_262100-282  3388   20002',
        '100-282  3450   50002',
        'ER155800 -04  30  9-28234002818000M07',
        ' 800 600 200  20    5 70',
        '1872  792 605 8531015.... 8886600....... 362',
        '1775  824 616 8531014.... 8830600.....',
      ].join('\n')});
    messages.unshift({...avionics, id: 7, received_at: '2026-11-28T15:58:15.000Z', block_id: '0', more: false,
      text: [
        'O73BAC0857#10B.. 362',
        '  60  69 493  710  640    0    0000000000FA8',
        '  61  73 583  710  640    0    1000000000FA8',
        ' 86 97 96',
      ].join('\n')});
    const onboard = log.getByRole('button', {name: /Aircraft Condition Monitoring Report/});
    await onboard.click();
    await expect(reader.getByRole('heading', {name: 'Aircraft Condition Monitoring Report'})).toBeVisible();
    await expect(reader.getByText('Partial decode')).toBeVisible();
    await expect(reader.getByText('15:58:00')).toBeVisible();
    await reader.getByText('Raw text', {exact: true}).click();
    await expect(reader.getByText('Joined payload')).toBeVisible();
    await expect(reader.locator('pre')).toHaveCount(3);
    await expect(reader.locator('pre').nth(0)).toContainText('9-28234002818000M07');
    await expect(reader.locator('pre').nth(1)).toContainText('O73AAC0857#10B');
    await expect(reader.locator('pre').nth(2)).toContainText('O73BAC0857#10B');

    messages.unshift({...avionics, id: 8, label: 'BA', received_at: '2026-11-28T16:00:00.000Z',
      block_id: '1', more: false, text: wilco.replace('L03', 'L04').replace('ABDD', 'ABDC')});
    await expect(log.getByText('Label BA')).toHaveCount(2);

    const search = output.getByRole('searchbox', {name: 'Search output'});
    await search.fill('c-fiur sb016');
    await expect(log.getByRole('listitem')).toHaveCount(1);
    await expect(onboard).toBeVisible();
    await output.getByLabel('ACARS label', {exact: true}).selectOption('BA');
    await expect(output.getByText('No matching output.')).toBeVisible();
    await search.clear();
    await expect(log.getByRole('listitem')).toHaveCount(2);
    await output.getByLabel('ACARS label', {exact: true}).selectOption('');
    await output.getByLabel('Group messages').selectOption('aircraft');
    await expect(log.getByRole('list', {name: 'ACARS messages for C-FIUR'}).getByRole('listitem')).toHaveCount(4);
    const otherAircraft = log.getByRole('list', {name: 'ACARS messages for N123AB'});
    await expect(otherAircraft.getByRole('listitem')).toHaveCount(2);
    await search.fill('test message');
    await expect(otherAircraft.getByRole('listitem')).toHaveCount(1);
    await output.getByLabel('Group messages').selectOption('time');
    await search.clear();

    const tabs = page.getByRole('tablist', {name: 'Receiver panels'});
    await tabs.getByRole('tab', {name: 'Channel'}).click();
    await panel.getByRole('button', {name: 'Stop ACARS decoding'}).click();
    await expect(panel.getByRole('button', {name: 'Start ACARS decoding'})).toBeVisible();
    await tabs.getByRole('tab', {name: 'Output'}).click();
    await expect(log.getByText('Label Q0')).toBeVisible();
  } finally {
    await stopReceiver(request);
  }
});

test('channel selection and demodulation reuse the running IQ capture', async ({page, request}) => {
  await stopReceiver(request);
  const initial = {mode: 'wfm', frequency_hz: 98100000};
  const sweptTune = await request.post('/api/listen', {data: initial});
  expect(sweptTune.status()).toBe(409);
  await page.addInitScript(() => {
    const original = AudioNode.prototype.connect;
    AudioNode.prototype.connect = function (destination, ...options) {
      if (this instanceof AudioWorkletNode) {
        const splitter = this.context.createChannelSplitter(2);
        original.call(this, splitter);
        window.channelTestAnalysers = [0, 1].map(channel => {
          const analyser = this.context.createAnalyser();
          analyser.fftSize = 4096;
          analyser.smoothingTimeConstant = 0.1;
          original.call(splitter, analyser, channel);
          return analyser;
        });
      }
      return original.call(this, destination, ...options);
    };
  });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const listenState = async () => (await (await request.get('/api/listen')).json());
  const sweep = async () => (await (await request.get('/api/sweep')).json());

  try {
    await page.goto('/');
    const sidePanels = page.getByRole('group', {name: 'Side panels'});
    const open = sidePanels.getByRole('button', {name: 'Channel', exact: true});
    const bookmarks = sidePanels.getByRole('button', {name: 'Bookmarks', exact: true});
    await expect(open).toBeEnabled();
    await open.click();
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    await bookmarks.click();
    const saved = page.getByRole('complementary', {name: 'Spectrum bookmarks'});
    await expect(saved.getByRole('heading', {name: 'Bookmarks'})).toBeVisible();
    await expect(open).toHaveAttribute('aria-expanded', 'false');
    await expect(bookmarks).toHaveAttribute('aria-expanded', 'true');
    const tabs = page.getByRole('tablist', {name: 'Receiver panels'});
    await tabs.getByRole('tab', {name: 'Channel'}).click();
    await panel.getByRole('button', {name: 'Close channel controls'}).click();
    await expect(open).toBeFocused();
    await expect(open).toHaveAttribute('aria-expanded', 'false');
    await expect(tabs).toBeHidden();
    await open.click();
    await expect(panel.getByRole('button', {name: 'Listen', exact: true})).toBeDisabled();
    await expect(panel.getByText('Zoom in until the dashboard shows Continuous capture.')).toBeVisible();
    expect((await request.post('/api/focus', {data: [97800000, 99000000]})).ok()).toBe(true);
    await expect.poll(async () => (await listenState()).capture?.center_hz).toBe(98400000);
    await expect.poll(async () => (await sweep()).capture_focus).toEqual([97800000, 99000000]);
    await page.reload();
    await expect(page.locator('#state')).toHaveText('Demo · Continuous capture');
    await open.click();
    const originalCapture = (await listenState()).capture;
    const before = await sweep();
    const spectrum = page.locator('#plot');
    const surveyLabel = await spectrum.getAttribute('aria-label');
    await expect(panel.getByLabel('Frequency (MHz)')).toHaveValue('98.4');
    await expect(panel.getByLabel('Demodulator').locator('option')).toHaveCount(10);
    const plot = await spectrum.boundingBox();
    expect((await panel.boundingBox()).x).toBeGreaterThanOrEqual(plot.x + plot.width);
    await page.mouse.click(plot.x + 58 + (plot.width - 78) * 0.25, plot.y + plot.height / 2);
    await expect.poll(async () => Number(await panel.getByLabel('Frequency (MHz)').inputValue())).toBeCloseTo(98.1, 2);
    expect((await listenState()).settings).toBe(null);
    await expect(page.locator('.channel-waterfall-passband')).toBeVisible();
    await panel.getByRole('button', {name: 'Listen', exact: true}).click();
    await expect(panel.getByRole('status')).toHaveText('Playing audio');
    const measurements = panel.getByRole('group', {name: 'Channel measurements'});
    await expect(measurements).toContainText(/Power-?\d+\.\d dBFS/);
    await expect(measurements).toContainText(/Est\. SNR-?\d+\.\d dB/);
    await spectrum.hover({position: {x: plot.width / 2, y: plot.height / 2}});
    await expect(page.locator('#reading')).toContainText('MHz');
    await expect(page.locator('#reading')).not.toContainText('dBFS');
    await panel.getByRole('heading', {name: 'Channel'}).hover();
    await expect(measurements).toBeVisible();
    await expect.poll(() => dominantTone(page)).toBeCloseTo(996.09, 1);
    expect((await listenState()).capture).toEqual(originalCapture);
    expect((await sweep()).windows).toBeGreaterThan(before.windows);
    await expect(spectrum).toHaveAttribute('aria-label', surveyLabel);
    await expect(page.getByText('Waterfall · newest at top')).toBeVisible();

    const permitted = (await listenState()).settings;
    const rejected = await request.post('/api/listen', {data: {...permitted, frequency_hz: 433920000}});
    expect(rejected.status()).toBe(409);
    expect((await listenState()).settings).toEqual(permitted);
    const activePlot = await spectrum.boundingBox();
    await page.mouse.click(activePlot.x + 58 + (activePlot.width - 78) * 0.30, activePlot.y + activePlot.height / 2);
    await expect.poll(async () => (await listenState()).settings.frequency_hz).toBeGreaterThan(98110000);
    expect((await listenState()).capture).toEqual(originalCapture);

    await panel.getByLabel('Demodulator').selectOption('wfm_stereo');
    await panel.getByLabel('Frequency (MHz)').fill('98.6');
    const rds = panel.getByRole('group', {name: 'RDS', exact: true});
    await expect(panel.getByText('Stereo locked')).toBeVisible();
    await expect.poll(() => dominantTone(page)).toBeCloseTo(996.09, 1);
    await expect.poll(() => dominantTone(page, 1)).toBeCloseTo(1699.22, 1);
    await expect(rds.getByText('DEMO FM')).toBeVisible();
    await expect(rds.getByText('CAFE')).toBeVisible();
    const quality = rds.getByRole('group', {name: 'RDS reception quality'});
    await expect(quality.getByText('Last 5 s')).toBeVisible();
    await expect(quality.getByText('Passed')).toBeVisible();
    await expect(quality.getByText('Corrected')).toBeVisible();
    await expect(quality.getByText('Rejected')).toBeVisible();
    await expect(rds.getByText('Pop music')).toBeVisible();
    await expect(rds.getByText('Traffic service')).toBeVisible();
    await expect(rds.getByText('98.1 · 100.7 MHz')).toBeVisible();
    const fm = panel.getByRole('group', {name: 'Broadcast FM details'});
    await expect(fm.getByText('19 kHz pilot')).toBeVisible();
    await expect(fm.getByText('100.0%')).toBeVisible();
    const textCells = rds.locator('.rds-text-cell');
    await expect(textCells).toHaveCount(64);
    await expect(textCells.nth(16)).toHaveText('e');
    await expect(textCells.nth(6)).toHaveAttribute('data-state', 'received');
    await expect(textCells.nth(26)).toHaveAttribute('data-state', 'unused');
    await expect(rds.getByText('Stereo and RDS test signal')).toHaveCount(1);
    await expect(rds.getByText('26/26 characters')).toBeVisible();
    expect((await listenState()).capture).toEqual(originalCapture);

    const textField = (await listenState()).broadcast.rds.radiotext_field;
    const restart = page.waitForResponse(response => response.url().endsWith('/api/listen')
      && response.request().method() === 'POST');
    await panel.getByLabel('De-emphasis').selectOption('75');
    const restarted = await (await restart).json();
    expect(restarted.broadcast.rds).toMatchObject({locked: false, radiotext_field: textField});
    await expect(rds.getByText('Stereo and RDS test signal')).toHaveCount(1);
    await expect(panel.getByRole('status')).toHaveText('Playing audio');

    await panel.getByLabel('Frequency (MHz)').fill('98.1');
    await expect(panel.getByText('Mono fallback · waiting for stereo pilot')).toBeVisible();
    await expect(rds.getByText('DEMO FM')).toHaveCount(0);
    await expect.poll(() => dominantTone(page, 1)).toBeCloseTo(996.09, 1);

    await panel.getByLabel('Demodulator').selectOption('iq');
    await panel.getByLabel('Frequency (MHz)').fill('98.1');
    await expect(panel.getByRole('button', {name: 'Apply channel settings'})).toHaveCount(0);
    await expect.poll(async () => (await listenState()).settings.frequency_hz).toBe(98100000);
    await expect(panel.getByRole('status')).toHaveText('Streaming IQ');
    await expect(panel.getByLabel('IQ stream URL')).toHaveValue(/\/api\/listen\/iq$/);
    const iqFrame = await page.evaluate(async () => {
      const response = await fetch('/api/listen/iq');
      const reader = response.body.getReader();
      let data = new Uint8Array();
      try {
        while (data.length < 12) {
          const {value} = await reader.read();
          data = new Uint8Array([...data, ...value]);
        }
        const samples = new DataView(data.buffer).getUint32(8, true);
        while (data.length < 12 + samples * 8) {
          const {value} = await reader.read();
          data = new Uint8Array([...data, ...value]);
        }
        return samples;
      } finally {
        await reader.cancel();
      }
    });
    expect(iqFrame).toBeGreaterThan(0);
    expect((await listenState()).capture).toEqual(originalCapture);
    await panel.getByRole('button', {name: 'Stop IQ stream'}).click();
    await expect(panel.getByLabel('Frequency (MHz)')).toHaveValue('98.1');
    expect((await listenState()).capture).toEqual(originalCapture);

    expect((await request.post('/api/focus', {data: [433500000, 434300000]})).ok()).toBe(true);
    await expect.poll(async () => (await listenState()).capture?.center_hz).toBe(433900000);
    await page.reload();
    await open.click();
    await panel.getByLabel('Demodulator').selectOption('nfm');
    await panel.getByLabel('Frequency (MHz)').fill('433.92');
    await panel.getByRole('button', {name: 'Listen', exact: true}).click();
    await expect(panel.getByRole('status')).toHaveText('Playing audio');
    await expect.poll(() => dominantTone(page)).toBeCloseTo(703.125, 1);
    await panel.getByLabel('Squelch (dBFS)').fill('-10');
    await expect(panel.getByRole('status')).toHaveText('Squelched');
    await expect.poll(() => dominantTone(page)).toBe(0);
    await page.getByRole('button', {name: 'Full spectrum'}).click();
    await expect(page.locator('#state')).toHaveText('Demo · Sweeping');
    expect(errors).toEqual([]);
  } finally {
    await stopReceiver(request);
  }
});
