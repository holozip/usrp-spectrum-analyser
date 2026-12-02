import {expect, test} from '@playwright/test';

test('an observed Orbit peer can be added from a narrow view and reopened without duplicating it', async ({page, request}) => {
  const focus = [154850000, 154950000];
  const listen = async () => (await (await request.get('/api/listen')).json());
  await request.post('/api/listen', {data: {stop: 'full'}});
  try {
    expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
    await expect.poll(async () => (await listen()).capture?.focus).toEqual(focus);
    expect((await request.post('/api/listen', {data: {mode: 'vhf_qpsk', frequency_hz: 154908200}})).ok()).toBe(true);
    expect((await request.post('/api/listen/channels', {data: {mode: 'am', frequency_hz: 155300000}})).ok()).toBe(true);
    await page.goto('/');
    const channel = page.getByRole('complementary', {name: 'Channel controls'});
    const peer = channel.getByRole('region', {name: 'Orbit peer'});
    await expect(peer).toContainText('Observed uplink · 143.9073 MHz');
    await peer.getByRole('button', {name: 'Add uplink channel'}).click();
    await expect(channel.getByRole('tab', {name: '143.9073 MHz · Orbit LN'})).toHaveAttribute('aria-selected', 'true');
    await expect(peer).toContainText('Observed downlink · 154.9073 MHz');
    await expect.poll(async () => {
      const state = await listen();
      return state.applied_revision === state.revision
        && state.channels.length === 2
        && state.channels.every(item => item.applied_revision === item.revision);
    }, {timeout: 10000}).toBe(true);
    const current = await listen();
    expect(current.capture.focus[0]).toBeLessThan(143907300);
    expect(current.capture.focus[1]).toBeGreaterThan(155300000);
    expect(current.settings.frequency_hz).toBe(154908200);
    expect(current.channels.map(item => item.settings.frequency_hz)).toEqual([155300000, 143907300]);
    await peer.getByRole('button', {name: 'Open downlink channel'}).click();
    await expect(channel.getByRole('tab', {name: '154.9082 MHz · Orbit LN'})).toHaveAttribute('aria-selected', 'true');
    expect((await listen()).channels).toHaveLength(2);
  } finally {
    await request.post('/api/listen', {data: {stop: 'full'}});
  }
});

test('an active Orbit session renders against a receiver started before multi-channel support', async ({page, request}) => {
  let grouped = false;
  await page.route('**/api/sweep', async route => {
    const response = await route.fetch();
    const metadata = await response.json();
    delete metadata.listen.additional_channels;
    delete metadata.listen.max_orbit_channels;
    delete metadata.listen.channels;
    if (grouped && metadata.listen.settings?.mode === 'vhf_qpsk') {
      metadata.listen.settings.mode = 'orbit_ln';
      const [center] = metadata.listen.orbit_activity;
      metadata.listen.orbit_activity = [-125000, 0, 125000].map(offset =>
        ({...center, frequency_hz: center.frequency_hz + offset}));
    }
    await route.fulfill({response, json: metadata});
  });
  try {
    expect((await request.post('/api/focus', {data: [154500000, 155200000]})).ok()).toBe(true);
    await expect.poll(async () => (await (await request.get('/api/listen')).json()).capture?.focus)
      .toEqual([154500000, 155200000]);
    expect((await request.post('/api/listen', {data: {mode: 'vhf_qpsk', frequency_hz: 154782300}})).ok()).toBe(true);
    await page.goto('/');
    const channel = page.getByRole('complementary', {name: 'Channel controls'});
    await expect(channel.getByRole('table', {name: 'Orbit carrier activity'})).toBeVisible();
    await expect(channel.getByText('Restart the receiver to enable adding Orbit channels.')).toBeVisible();
    await expect(channel.getByRole('button', {name: 'Add channel', exact: true})).toBeDisabled();
    await channel.getByLabel('Demodulator').selectOption({label: 'Air Band Monitor'});
    await expect(channel.getByRole('button', {name: 'Start Air Band Monitor'})).toHaveCount(0);
    await expect(channel.getByText('Restart the receiver to enable the Air Band Monitor channel.')).toBeVisible();

    grouped = true;
    await page.reload();
    await expect(channel.getByRole('table', {name: 'Orbit carrier activity'}).getByRole('rowheader'))
      .toHaveText(['154.6573', '154.7823', '154.9073']);
    await expect(page.locator('.channel-waterfall-passband')).toHaveCount(3);
  } finally {
    await request.post('/api/listen', {data: {stop: 'full'}});
    await page.unrouteAll({behavior: 'wait'});
  }
});

test('Orbit channels can be added, edited, removed and captured together', async ({page, request}) => {
  const center = 154782300;
  let hasActivity = false;
  let droppedIqBlock = false;
  await page.route('**/api/sweep', async route => {
    const response = await route.fetch();
    const metadata = await response.json();
    if (hasActivity && metadata.listen.settings?.mode === 'vhf_qpsk') {
      const carrier = metadata.listen.orbit_activity.find(carrier => carrier.frequency_hz === center);
      if (carrier) Object.assign(carrier, {verified: 128, data: 10, qam64: 6, undecoded: 2});
    }
    if (droppedIqBlock) {
      for (const channel of [metadata.listen, ...metadata.listen.channels]) {
        if (channel.settings?.mode === 'vhf_qpsk') channel.applied_revision = null;
      }
    }
    await route.fulfill({response, json: metadata});
  });

  expect((await request.post('/api/focus', {data: [154500000, 155200000]})).ok()).toBe(true);
  await page.goto('/');
  const channelTab = page.getByRole('button', {name: 'Channel', exact: true});
  await channelTab.click();
  const channel = page.getByRole('complementary', {name: 'Channel controls'});
  await channel.getByLabel('Demodulator').selectOption('vhf_qpsk');
  await channel.getByLabel('Frequency (MHz)', {exact: true}).fill('154.7823');

  try {
    const startCapture = channel.getByRole('button', {name: 'Start capture', exact: true});
    await expect(startCapture).toBeDisabled();
    await channel.getByRole('button', {name: 'Start Orbit LN decoding'}).click();
    await expect(channel.getByRole('status')).toHaveText('Decoding Orbit LN');
    const table = channel.getByRole('table', {name: 'Orbit carrier activity'});
    await expect(table.getByRole('rowheader')).toHaveText(['154.7823']);
    await expect(page.locator('.channel-waterfall-passband')).toHaveCount(1);
    for (const [frequency, width] of [['154.6573', '12.5'], ['154.9073', '20']]) {
      await channel.getByRole('button', {name: 'Add channel', exact: true}).click();
      const editor = channel.getByRole('form', {name: 'New channel'});
      await editor.getByLabel('Demodulator').selectOption('vhf_qpsk');
      const field = editor.getByLabel('Frequency (MHz)');
      await field.fill('154.7823');
      await expect(editor.getByRole('button', {name: 'Start channel'})).toBeDisabled();
      await field.fill(frequency);
      await editor.getByLabel('Filter (kHz)').fill(width);
      await editor.getByRole('button', {name: 'Start channel'}).click();
      await expect(editor).toHaveCount(0);
    }
    await expect(table.getByRole('rowheader')).toHaveText(['154.6573', '154.7823', '154.9073']);
    await expect(page.locator('.channel-waterfall-passband')).toHaveCount(3);
    const added = await (await request.get('/api/listen')).json();
    expect(added.channels.map(({settings}) => [settings.frequency_hz, settings.filter_hz]))
      .toEqual([[154657300, 12500], [154907300, 20000]]);
    const first = added.channels[0];
    const stale = await request.post(`/api/listen/channels/${first.id}`, {
      data: {settings: null, revision: first.revision - 1},
    });
    expect(stale.status()).toBe(409);
    hasActivity = true;
    await expect(table.getByRole('row').filter({hasText: '154.7823'}).getByRole('cell'))
      .toHaveText(['128', '10', '6', '2']);

    expect((await request.post('/api/listen/channels', {
      data: {mode: 'am', frequency_hz: 154850000},
    })).ok()).toBe(true);
    const tabs = channel.getByRole('tablist', {name: 'Tuned channels'});
    const am = tabs.getByRole('tab', {name: '154.85 MHz · AM'});
    const orbit = tabs.getByRole('tab', {name: /154\.9073 MHz/});
    const capture = channel.getByRole('region', {name: 'Packet capture'});
    await am.click();
    await expect(capture).toHaveCount(0);
    await orbit.click();
    await expect(capture.getByText('Next capture · 154.6573, 154.7823, 154.9073 MHz', {exact: true})).toBeVisible();

    droppedIqBlock = true;
    await expect(channel.getByRole('status')).toContainText('Starting…');
    await expect(startCapture).toBeEnabled();
    await startCapture.click();
    droppedIqBlock = false;
    const stopCapture = channel.getByRole('button', {name: 'Stop capture'});
    await expect(stopCapture).toBeEnabled();
    await expect(capture.getByRole('table', {name: 'Recording channels'}).getByRole('rowheader'))
      .toHaveText(['154.6573', '154.7823', '154.9073']);
    await am.click();
    await expect(capture).toHaveCount(0);
    expect((await (await request.get('/api/listen')).json()).orbit_capture.status).toBe('recording');
    await tabs.getByRole('tab', {name: /154\.6573 MHz/}).click();
    await expect(stopCapture).toBeEnabled();
    await channel.getByRole('button', {name: 'Close channel controls'}).click();
    await page.getByRole('button', {name: 'Output', exact: true}).click();
    const output = page.locator('#output-tabpanel');
    await expect(output.getByRole('heading', {name: 'Output'})).toBeVisible();
    await expect(output.getByRole('button', {name: 'VHF QPSK', exact: true})).toHaveCount(0);
    expect((await (await request.get('/api/listen')).json()).orbit_capture.status).toBe('recording');

    await channelTab.click();
    await stopCapture.click();
    await expect(channel.getByText(/Capture saved/)).toBeVisible();
    await am.click();
    await expect(capture).toHaveCount(0);
    await orbit.click();
    await expect(capture.getByRole('table', {name: 'Last capture channels'}).getByRole('rowheader'))
      .toHaveText(['154.6573', '154.7823', '154.9073']);
    const pcapDownload = page.waitForEvent('download');
    await channel.getByRole('link', {name: 'Download PCAPNG'}).click();
    expect((await pcapDownload).suggestedFilename()).toMatch(/^orbit-.*-154782300-.*\.pcapng$/);
    const luaDownload = page.waitForEvent('download');
    await channel.getByRole('link', {name: 'Wireshark definitions (.lua)'}).click();
    expect((await luaDownload).suggestedFilename()).toBe('orbit-ln.lua');

    // This verifies the browser requests a local launch without starting a GUI in CI.
    await page.route('**/api/listen/orbit-capture', async route => {
      if (route.request().postDataJSON().action === 'open') {
        await route.fulfill({status: 200, json: {}});
      } else {
        await route.continue();
      }
    });
    const openRequest = page.waitForRequest(req => req.url().endsWith('/api/listen/orbit-capture') &&
      req.postDataJSON()?.action === 'open');
    await channel.getByRole('button', {name: 'Open in Wireshark'}).click();
    await openRequest;

    await tabs.getByRole('tab', {name: /154\.9073 MHz/}).click();
    const editor = channel.getByRole('tabpanel', {name: /154\.9073 MHz/}).getByRole('form', {name: 'Edit channel'});
    await expect(editor.getByRole('button', {name: 'Save channel'})).toHaveCount(0);
    await editor.getByLabel('Frequency (MHz)').fill('154.91');
    await expect(table.getByRole('rowheader')).toHaveText(['154.6573', '154.7823', '154.91']);
    await tabs.getByRole('tab', {name: /154\.6573 MHz/}).click();
    await channel.getByRole('tabpanel', {name: /154\.6573 MHz/}).getByRole('button', {name: 'Stop channel'}).click();
    await expect(table.getByRole('rowheader')).toHaveText(['154.7823', '154.91']);
    await tabs.getByRole('tab', {name: /154\.7823 MHz/}).click();
    await channel.getByRole('button', {name: 'Stop Orbit LN decoding'}).click();
    await expect(table.getByRole('rowheader')).toHaveText(['154.91']);
  } finally {
    await request.post('/api/listen', {data: {stop: 'full'}});
    await page.unrouteAll({behavior: 'wait'});
  }
});
