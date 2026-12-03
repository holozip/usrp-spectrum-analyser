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

test('one IQ mode streams narrow, DAB-width, and full-view passbands', async ({page, request}) => {
  const streamRate = () => page.evaluate(async () => {
    const controller = new AbortController();
    try {
      const response = await fetch('/api/listen/iq', {signal: controller.signal});
      return response.headers.get('X-IQ-Rate-Hz');
    } finally {
      controller.abort();
    }
  });
  await stopReceiver(request);
  try {
    expect((await request.post('/api/focus', {data: [153782300, 155782300]})).ok()).toBe(true);
    await page.goto('/');
    await page.getByRole('button', {name: 'Channel', exact: true}).click();
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    await panel.getByLabel('Frequency (MHz)').fill('154.7823');
    const demodulator = panel.getByLabel('Demodulator');
    await expect(demodulator.locator('option[value^="iq"]')).toHaveCount(1);
    await demodulator.selectOption('iq');
    const filter = panel.getByLabel('Filter (kHz)');
    await expect(filter).toHaveValue('25');
    await panel.getByRole('button', {name: 'Start IQ stream'}).click();
    await expect(panel.getByRole('status')).toHaveText('Streaming IQ');
    await expect(panel.getByText('48 kS/s · complex float32', {exact: true})).toBeVisible();
    expect(await streamRate()).toBe('48000');

    await filter.fill('320');
    await expect(panel.getByText('480 kS/s · complex float32', {exact: true})).toBeVisible();
    await expect(panel.getByRole('status')).toHaveText('Streaming IQ');
    expect(await streamRate()).toBe('480000');

    await filter.fill('1640');
    await expect(panel.getByText('2.048 MS/s · complex float32', {exact: true})).toBeVisible();
    await expect(panel.getByRole('status')).toHaveText('Streaming IQ');
    expect(await streamRate()).toBe('2048000');

    await expect(panel.getByRole('button', {name: 'Use spectrum view'})).toHaveCount(0);
    const spectrum = page.getByRole('group', {name: 'Spectrum channel markers'});
    const upperEdge = spectrum.getByRole('slider', {name: /upper filter edge/});
    const plot = await spectrum.boundingBox();
    const upper = await upperEdge.boundingBox();
    await page.mouse.move(upper.x + upper.width / 2, upper.y + upper.height / 2);
    await page.mouse.down();
    await page.mouse.move(plot.x + plot.width + upper.width, upper.y + upper.height / 2, {steps: 5});
    await page.mouse.up();
    await expect(filter).toHaveValue('2000');
    await expect(filter).toHaveAttribute('max', '2000');
    await expect(panel.getByText('2.4 MS/s · complex float32', {exact: true})).toBeVisible();
    await expect(panel.getByRole('status')).toHaveText('Streaming IQ');
    expect(await streamRate()).toBe('2400000');

    const lower = await spectrum.getByRole('slider', {name: /lower filter edge/}).boundingBox();
    await page.mouse.move(lower.x + lower.width / 2, lower.y + lower.height / 2);
    await page.mouse.down();
    await page.mouse.move(lower.x + lower.width / 2 + plot.width / 4, lower.y + lower.height / 2, {steps: 5});
    await page.mouse.up();
    await expect.poll(async () => Number(await filter.inputValue())).toBeCloseTo(1000, -1);
    await expect(panel.getByLabel('Frequency (MHz)')).toHaveValue('154.7823');

    await filter.fill('40');
    await expect(panel.getByText('48 kS/s · complex float32', {exact: true})).toBeVisible();
    expect(await streamRate()).toBe('48000');
  } finally {
    await stopReceiver(request);
  }
});

test('DAB discovers an ensemble before offering station playback', async ({page, request}) => {
  const listen = await (await request.get('/api/listen')).json();
  test.skip(!listen.dab_available, 'DAB requires SciPy and Numba');
  await stopReceiver(request);
  try {
    expect((await request.post('/api/focus', {data: [215978000, 217878000]})).ok()).toBe(true);
    await page.goto('/');
    await page.getByRole('button', {name: 'Channel', exact: true}).click();
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    await panel.getByLabel('Frequency (MHz)').fill('216.928');
    await panel.getByLabel('Demodulator').selectOption('dab');
    await expect(panel.getByLabel('Filter (kHz)')).toHaveValue('1640');
    await panel.getByRole('button', {name: 'Start DAB'}).click();
    await expect(panel.getByText('Searching for a DAB ensemble…')).toBeVisible();
    await expect(panel.getByRole('status')).toHaveText('DAB receiver running');
    const state = await (await request.get('/api/listen')).json();
    expect(state.audio_channels).toBe(2);
    expect(state.dab.locked).toBe(false);
    const stale = await request.post('/api/listen/dab-station', {data: {station: null, revision: state.revision - 1}});
    expect(stale.status()).toBe(409);
    const noStation = await request.post('/api/listen/dab-station',
      {data: {station: 'C234:3', revision: state.revision}});
    expect(noStation.status()).toBe(400);
  } finally {
    await stopReceiver(request);
  }
});

test('DAB card shows the selected station logo, tagged fields, and plain radio text fallback', async ({page, request}) => {
  await stopReceiver(request);
  const focus = [215978000, 217878000];
  expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
  await expect.poll(async () => (await (await request.get('/api/listen')).json()).capture?.focus).toEqual(focus);
  const settings = {mode: 'dab', frequency_hz: 216928000, filter_hz: 1640000, squelch_dbfs: null, deemphasis_us: 50};
  let nowPlaying = {title: null, artist: null, text: 'Station text'};
  const logoId = 'a'.repeat(64);
  let logo = null;
  await page.route(`**/api/listen/dab-logo/${logoId}`, route => route.fulfill({contentType: 'image/png',
    body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=', 'base64')}));
  await page.route('**/api/sweep', async route => {
    const response = await route.fetch();
    const data = await response.json();
    Object.assign(data.listen, {settings, dab_available: true, revision: 1, applied_revision: 1,
      dab: {locked: true, ensemble: 'Test Ensemble', selected: 'C234:3', audio_locked: true, codecs: {dab: true, 'dab+': true},
        stations: [{id: 'C234:3', label: 'Test Station', codec: 'dab', bitrate_kbps: 80}],
        now_playing: nowPlaying, station_logo: logo}});
    await route.fulfill({response, json: data});
  });
  try {
    await page.goto('/');
    const card = page.getByRole('region', {name: 'DAB channel information'});
    const details = card.getByRole('region', {name: 'Now Playing'});
    await expect(card.getByText('Test Ensemble')).toBeVisible();
    await expect(card.getByRole('combobox', {name: 'Station', exact: true})).toBeVisible();
    await expect(card.getByRole('group', {name: 'Channel measurements'})).toBeVisible();
    await expect(card.getByRole('button', {name: 'Play audio'})).toBeVisible();
    await expect(details.getByText('Station text')).toBeVisible();
    await expect(details.getByRole('img')).toHaveCount(0);
    logo = {id: logoId, width: 1, height: 1};
    const image = details.getByRole('img', {name: 'Test Station broadcast logo'});
    await expect(image).toBeVisible();
    await expect.poll(() => image.evaluate(element => element.naturalWidth)).toBe(1);
    nowPlaying = {title: '<Test Track>', artist: 'Test Artist', text: 'Station text'};
    await expect(details.getByText('<Test Track>', {exact: true})).toBeVisible();
    await expect(details.getByText('Test Artist')).toBeVisible();
    await expect(details.getByText('Station text')).toHaveCount(0);
    nowPlaying = null;
    logo = null;
    await expect(details.getByText('Waiting for broadcast text…')).toBeVisible();
    await expect(image).toHaveCount(0);
  } finally {
    await stopReceiver(request);
  }
});

test('additional channels run different demodulators and can be stopped independently', async ({page, request}) => {
  await stopReceiver(request);
  const focus = [97800000, 99000000];
  const listen = async () => (await (await request.get('/api/listen')).json());
  try {
    expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
    await expect.poll(async () => (await listen()).capture?.focus).toEqual(focus);
    expect((await request.post('/api/listen', {data: {mode: 'wfm', frequency_hz: 98100000}})).ok()).toBe(true);
    await page.goto('/');
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    for (const [mode, frequency] of [['wfm_stereo', '98.6'], ['iq', '98.6'], ['am', '98.25']]) {
      await panel.getByRole('button', {name: 'Add channel', exact: true}).click();
      const editor = panel.getByRole('form', {name: 'New channel'});
      await editor.getByLabel('Demodulator').selectOption(mode);
      await editor.getByLabel('Frequency (MHz)').fill(frequency);
      await editor.getByRole('button', {name: 'Start channel'}).click();
      await expect(editor).toHaveCount(0);
    }
    const tabs = panel.getByRole('tablist', {name: 'Tuned channels'});
    await expect(tabs.getByRole('tab')).toHaveCount(4);
    await expect(tabs.getByRole('tab', {name: /98\.25 MHz · AM/})).toHaveAttribute('aria-selected', 'true');
    await expect.poll(async () => (await listen()).channels.filter(channel =>
      channel.applied_revision === channel.revision && Number.isFinite(channel.power_dbfs)).length).toBe(3);
    await expect(page.locator('.channel-waterfall-passband')).toHaveCount(4);

    const stereoTab = tabs.getByRole('tab', {name: /WFM Stereo/});
    await stereoTab.click();
    const stereo = panel.getByRole('tabpanel', {name: /WFM Stereo/});
    await stereo.getByRole('button', {name: 'Play channel audio'}).click();
    await expect(stereo.getByText('Playing audio')).toBeVisible();
    await stereoTab.press('ArrowRight');
    const iqTab = tabs.getByRole('tab', {name: /MHz · IQ/});
    await expect(iqTab).toBeFocused();
    const iq = panel.getByRole('tabpanel', {name: /MHz · IQ/});
    await expect(iq.getByRole('button', {name: 'Save channel'})).toHaveCount(0);
    await iq.getByLabel('Filter (kHz)').fill('27');
    await expect.poll(async () => (await listen()).channels[1].settings.filter_hz).toBe(27000);
    const url = await iq.getByLabel('IQ stream URL').inputValue();
    const readIqFrame = () => page.evaluate(async path => {
      const response = await fetch(path);
      const reader = response.body.getReader();
      try {
        const {value} = await reader.read();
        return [response.headers.get('X-IQ-Rate-Hz'), value.byteLength > 12];
      } finally {
        await reader.cancel();
      }
    }, url);
    expect(await readIqFrame()).toEqual(['48000', true]);
    await iq.getByLabel('Filter (kHz)').fill('160');
    await expect(iq.getByText('480 kS/s · complex float32', {exact: true})).toBeVisible();
    await expect(iq.getByRole('status')).toHaveText(/^Running/);
    expect(await readIqFrame()).toEqual(['480000', true]);

    const spectrumMarkers = page.getByRole('group', {name: 'Spectrum channel markers'});
    const waterfallMarkers = page.getByRole('group', {name: 'Waterfall channel markers'});
    await expect(spectrumMarkers.getByRole('button')).toHaveCount(4);
    await expect(waterfallMarkers.getByRole('button')).toHaveCount(4);
    const iqMarker = spectrumMarkers.getByRole('button', {name: 'Tune 98.6 MHz · IQ'});
    const stereoMarker = spectrumMarkers.getByRole('button', {name: 'Tune 98.6 MHz · WFM Stereo'});
    await expect(iqMarker).toHaveText('98.6 · IQ');
    expect((await iqMarker.boundingBox()).y).not.toBe((await stereoMarker.boundingBox()).y);
    await stereoMarker.click();
    await expect(stereoTab).toHaveAttribute('aria-selected', 'true');
    await iqMarker.press('ArrowRight');
    await expect(iqTab).toHaveAttribute('aria-selected', 'true');
    await expect.poll(async () => (await listen()).channels[1].settings.frequency_hz).toBe(98600100);
    await spectrumMarkers.getByRole('slider', {name: /IQ upper filter edge/}).press('ArrowRight');
    await expect(iq.getByLabel('Filter (kHz)')).toHaveValue('160.2');
    await expect(iq.getByLabel('Frequency (MHz)')).toHaveValue('98.6001');

    const amMarker = waterfallMarkers.getByRole('button', {name: 'Tune 98.25 MHz · AM'});
    await expect(waterfallMarkers).toHaveText('');
    await expect(waterfallMarkers.locator('.channel-marker-line')).toHaveCount(4);
    await expect(amMarker).toBeVisible();
    await expect(waterfallMarkers.getByRole('button', {pressed: true})).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await amMarker.hover();
    await expect(amMarker).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expect(amMarker).toHaveCSS('border-top-width', '0px');
    const markerBox = await amMarker.boundingBox();
    const waterfall = await waterfallMarkers.boundingBox();
    const x = markerBox.x + markerBox.width / 2;
    const y = markerBox.y + markerBox.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + waterfall.width / 12, y, {steps: 6});
    await page.mouse.up();
    await expect.poll(async () => (await listen()).channels[2].settings.frequency_hz / 1e6).toBeCloseTo(98.35, 2);
    await expect(tabs.getByRole('tab', {name: /MHz · AM/})).toHaveAttribute('aria-selected', 'true');
    expect((await listen()).channels.slice(0, 2).map(channel => channel.settings.frequency_hz)).toEqual([98600000, 98600100]);
    expect((await listen()).settings.frequency_hz).toBe(98100000);

    const before = await listen();
    const amTab = tabs.getByRole('tab', {name: /MHz · AM/});
    await tabs.getByRole('button', {name: 'Stop and close 98.1 MHz · WFM', exact: true}).click();
    await expect.poll(async () => (await listen()).settings).toBe(null);
    await expect(tabs.getByRole('tab', {name: '98.1 MHz · WFM', exact: true})).toHaveCount(0);
    await expect(amTab).toHaveAttribute('aria-selected', 'true');

    await stereoTab.click();
    const closeStereo = tabs.getByRole('button', {name: 'Stop and close 98.6 MHz · WFM Stereo', exact: true});
    await page.route('**/api/listen/channels/' + before.channels[0].id, route => route.fulfill({
      status: 409, json: {error: 'The channel changed. Try again.'},
    }), {times: 1});
    await closeStereo.click();
    await expect(panel.getByRole('alert')).toHaveText('The channel changed. Try again.');
    await expect(stereoTab).toHaveAttribute('aria-selected', 'true');
    expect((await listen()).channels).toHaveLength(3);
    await closeStereo.click();
    await expect(tabs.getByRole('tab')).toHaveCount(2);
    await expect(iqTab).toBeFocused();
    const after = await listen();
    expect(after.channels.map(channel => [channel.id, channel.audio_epoch, channel.revision]))
      .toEqual(before.channels.slice(1).map(channel => [channel.id, channel.audio_epoch, channel.revision]));

    await panel.getByRole('button', {name: 'Add channel', exact: true}).click();
    await tabs.getByRole('button', {name: 'Discard New channel', exact: true}).click();
    await expect(tabs.getByRole('tab', {name: 'New channel', exact: true})).toHaveCount(0);
    await expect(iqTab).toBeFocused();
    expect((await listen()).channels).toHaveLength(2);

    await iqTab.press('Delete');
    await expect(iqTab).toHaveCount(0);
    await expect(amTab).toBeFocused();
    await expect.poll(async () => (await listen()).channels.map(channel => channel.id)).toEqual([after.channels[1].id]);
    await tabs.getByRole('button', {name: /Stop and close .* MHz · AM/}).click();
    await expect(tabs.getByRole('tab', {name: 'Tune channel'})).toBeFocused();
    expect((await listen()).channels).toHaveLength(0);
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
    const modeOptions = panel.getByLabel('Demodulator').locator('option');
    expect(await modeOptions.evaluateAll(options => options.map(option => option.value))).toEqual(expect.arrayContaining([
      'usb', 'lsb', 'nfm', 'wfm', 'wfm_stereo', 'am', 'acars', 'pager', 'telemetry', 'vhf_qpsk', 'air_band_monitor', 'iq',
    ]));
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
    await expect(panel.getByRole('button', {name: 'Start IQ stream'})).toBeEnabled();
    await expect(panel.getByLabel('Frequency (MHz)')).toHaveValue('98.1');
    expect((await listenState()).capture).toEqual(originalCapture);

    await panel.getByLabel('Demodulator').selectOption('usb');
    const edges = page.getByRole('group', {name: 'Spectrum channel markers'}).getByRole('slider');
    await expect(edges).toHaveCount(1);
    await expect(edges).toHaveAccessibleName(/USB upper filter edge/);
    await edges.press('ArrowRight');
    await expect(panel.getByLabel('Filter (kHz)')).toHaveValue('2.71');
    await expect(panel.getByLabel('Frequency (MHz)')).toHaveValue('98.1');
    expect((await listenState()).settings).toBeNull();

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

test('a second client can retune before a primary auto-edit reaches the receiver', async ({page, request}) => {
  await stopReceiver(request);
  const focus = [144.8e6, 145.2e6];
  const listen = async () => (await request.get('/api/listen')).json();
  try {
    expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
    await expect.poll(async () => (await listen()).capture?.focus).toEqual(focus);
    const tune = {mode: 'am', frequency_hz: 145e6, filter_hz: 10000};
    const start = await request.post('/api/listen', {data: tune});
    expect(start.ok()).toBe(true);
    const {revision} = await start.json();
    const newFrequency = 145100000;
    await page.route('**/api/listen', async route => {
      if (route.request().method() === 'POST') {
        const result = await request.post('/api/listen', {data: {...tune, frequency_hz: newFrequency}});
        expect(result.ok()).toBe(true);
      }
      await route.continue();
    });
    await page.goto('/');
    const panel = page.getByRole('complementary', {name: 'Channel controls'});
    const edit = page.waitForResponse(response => response.url().endsWith('/api/listen') && response.request().method() === 'POST');
    await panel.getByLabel('Filter (kHz)').fill('12');
    const response = await edit;
    expect(response.request().postDataJSON()).toMatchObject({settings: {...tune, filter_hz: 12000}, revision});
    expect(response.status()).toBe(409);
    await expect(panel.getByLabel('Frequency (MHz)')).toHaveValue('145.1');
    await expect(panel.getByLabel('Filter (kHz)')).toHaveValue('10');
    expect((await listen()).settings).toMatchObject({...tune, frequency_hz: newFrequency});
  } finally {
    await stopReceiver(request);
  }
});

test('a primary auto-edit keeps later local input while its request is in flight', async ({page, request}) => {
  await stopReceiver(request);
  const focus = [144.8e6, 145.2e6];
  const listen = async () => (await request.get('/api/listen')).json();
  const firstEdit = Promise.withResolvers();
  const release = Promise.withResolvers();
  try {
    expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
    await expect.poll(async () => (await listen()).capture?.focus).toEqual(focus);
    const tune = {mode: 'am', frequency_hz: 145e6, filter_hz: 10000};
    expect((await request.post('/api/listen', {data: tune})).ok()).toBe(true);
    await page.route('**/api/listen', async route => {
      if (route.request().method() === 'POST' && route.request().postDataJSON().settings?.filter_hz === 12000) {
        firstEdit.resolve();
        await release.promise;
      }
      await route.continue();
    });
    await page.goto('/');
    const filter = page.getByRole('complementary', {name: 'Channel controls'}).getByLabel('Filter (kHz)');
    await filter.fill('12');
    await firstEdit.promise;
    await filter.fill('14');
    release.resolve();
    await expect.poll(async () => (await listen()).settings.filter_hz).toBe(14000);
  } finally {
    release.resolve();
    await stopReceiver(request);
  }
});
