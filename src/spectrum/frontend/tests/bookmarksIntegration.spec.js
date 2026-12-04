import {expect, test} from '@playwright/test';

// This suite uses the test-only Python --demo server and in-memory database.
// Never point its baseURL at a live receiver.
const ownedIds = new Set();
async function expectAlignedFlags(page) {
  await expect.poll(() => page.evaluate(() => {
    const canvas = document.querySelector('#plot');
    const {width} = canvas.getBoundingClientRect();
    const overlay = document.querySelector('.bookmark-flags');
    const svg = overlay.querySelector('svg');
    const bounds = overlay.getBoundingClientRect();
    const flags = [...overlay.querySelectorAll('button')];
    const circles = [...svg.querySelectorAll('circle')];
    const expectedX = [101e6, 101.05e6, 101.1e6].map(hz => 58 + (hz - 100e6) / 2e6 * (width - 78));
    return Math.abs(Number(svg.getAttribute('width')) - width) < 1
      && flags.every(flag => {
        const box = flag.getBoundingClientRect();
        return box.left >= bounds.left && box.right <= bounds.right;
      })
      && circles.length === 3
      && circles.every((circle, index) => Math.abs(Number(circle.getAttribute('cx')) - expectedX[index]) < 1);
  })).toBe(true);
}
test.beforeEach(async ({baseURL}) => {
  expect(baseURL).toBe('http://127.0.0.1:18742');
});
test.afterEach(async ({playwright, baseURL}) => {
  // A fresh context keeps cleanup usable even if the test's request fixture times out.
  const cleanup = await playwright.request.newContext({baseURL});
  try {
    for (const id of ownedIds) await cleanup.delete('/api/bookmarks/' + id);
    ownedIds.clear();
    await cleanup.post('/api/listen', {data: {stop: 'full'}});
  } finally {await cleanup.dispose();}
});

test('HTTP-created bookmarks support UI edits, channel creation, external recall and deletion', async ({page, request}) => {
  await request.post('/api/focus', {data: [100e6, 102e6]});
  const stationName = 'API integration signal';
  const created = await request.post('/api/bookmarks', {data: {
    frequency_hz: 101e6, bandwidth_hz: 150e3, tag: 'Demo', title: stationName + ' · 101.0000 MHz',
    modulation: 'Broadcast FM', notes: 'Unverified demo observation',
  }});
  expect(created.status()).toBe(201);
  const bookmark = await created.json();
  ownedIds.add(bookmark.id);
  const path = '/api/bookmarks/' + bookmark.id;
    await page.goto('/');
    await expect(page.locator('#plot')).toHaveAttribute('aria-label', /100.0000 MHz to 102.0000 MHz/);
    await page.getByRole('button', {name: 'Bookmarks', exact: true}).click();
    const panel = page.getByRole('complementary', {name: 'Spectrum bookmarks'});
    await expect(panel.getByRole('rowheader', {name: bookmark.title, exact: true})).toBeVisible();
     await panel.getByRole('button', {name: 'Edit ' + bookmark.title, exact: true}).click();
     await expect(panel.getByLabel('Bandwidth (kHz)')).toHaveValue('150');
     await expect(panel.getByLabel('Tag', {exact: true})).toHaveValue('Demo');
     await panel.getByLabel('Bandwidth (kHz)').fill('200');
     await panel.getByLabel('Tag', {exact: true}).fill('Confirmed demo');
     await panel.getByLabel('Notes', {exact: true}).fill('Edited by the browser, stored on the server');
     await page.screenshot({path: 'test-results/bookmark-selection.png', fullPage: true});
    await panel.getByRole('button', {name: 'Save bookmark'}).click();
    const details = panel.getByRole('button', {name: 'Notes and details for ' + bookmark.title, exact: true});
    await details.click();
    await expect(panel.getByText('Edited by the browser, stored on the server', {exact: true})).toBeVisible();
     expect((await (await request.get(path)).json()).notes).toBe('Edited by the browser, stored on the server');
     expect(await (await request.get(path)).json()).toMatchObject({bandwidth_hz: 200e3, tag: 'Confirmed demo'});
    await page.reload();
    await page.getByRole('button', {name: 'Bookmarks', exact: true}).click();
     await details.click();
     await expect(panel.getByText('Edited by the browser, stored on the server', {exact: true})).toBeVisible();
    const listen = async () => (await (await request.get('/api/listen')).json());
    await expect.poll(async () => (await listen()).capture?.focus).toEqual([100e6, 102e6]);
    const started = await request.post('/api/listen', {data: {mode: 'iq', frequency_hz: 101100000}});
    expect(started.status()).toBe(200);
    const add = panel.getByRole('button', {name: '+ Channel from ' + bookmark.title, exact: true});
    await add.click();
    const channel = page.getByRole('complementary', {name: 'Channel controls'});
    const tabName = stationName + ' · 101 MHz';
    const added = channel.getByRole('tab', {name: tabName, exact: true});
    await expect(added).toHaveAttribute('aria-selected', 'true');
    const addedPanel = channel.getByRole('tabpanel', {name: tabName, exact: true});
    await expect(addedPanel.getByLabel('Filter (kHz)')).toHaveValue('200');
    const live = await listen();
    expect(live.settings).toMatchObject({frequency_hz: 101100000, mode: 'iq'});
    expect(live.channels.map(item => item.settings)).toMatchObject([{frequency_hz: 101e6, mode: 'wfm', filter_hz: 200e3}]);
    await page.getByRole('tab', {name: 'Bookmarks'}).click();
    await add.click();
    await expect(added).toHaveAttribute('aria-selected', 'true');
    expect((await listen()).channels).toHaveLength(1);
    let extra = (await listen()).channels[0];
    const retuned = await request.post('/api/listen/channels/' + extra.id, {
      data: {settings: {...extra.settings, frequency_hz: 101050000}, revision: extra.revision},
    });
    expect(retuned.ok()).toBe(true);
    const renamed = channel.getByRole('tab', {name: stationName + ' · 101.05 MHz', exact: true});
    await expect(renamed).toHaveAttribute('aria-selected', 'true');
    await page.reload();
    await expect(renamed).toBeVisible();
    extra = (await listen()).channels[0];
    await request.post('/api/listen/channels/' + extra.id, {data: {settings: null, revision: extra.revision}});
    await page.getByRole('tab', {name: 'Bookmarks'}).click();
    await panel.getByRole('button', {name: 'Close bookmarks'}).click();
    const recalled = await request.post(path + '/tune', {data: {span_hz: 500e3}});
    expect(recalled.status()).toBe(200);
    await expect(page.locator('#plot')).toHaveAttribute('aria-label', /100.7500 MHz to 101.2500 MHz/);
    await expect(channel.getByLabel('Demodulator')).toHaveValue('wfm');
    await expect(channel.getByLabel('Frequency (MHz)')).toHaveValue('101');
    expect((await listen()).settings).toMatchObject({frequency_hz: 101e6, mode: 'wfm', filter_hz: 200e3});
    const sweep = await (await request.get('/api/sweep')).json();
    expect(sweep.focus).toEqual([100.75e6, 101.25e6]);
    expect(sweep.navigation_revision).toBe((await recalled.json()).navigation_revision);
    await page.getByRole('button', {name: 'Bookmarks', exact: true}).click();
    expect((await request.delete(path)).status()).toBe(200);
    ownedIds.delete(bookmark.id);
    await expect(panel.getByRole('rowheader', {name: bookmark.title, exact: true})).toHaveCount(0);
});

test('bookmark controls and plot flags fit on desktop and phone', async ({page, request}) => {
  await request.post('/api/focus', {data: [100e6, 102e6]});
  const longTitle = 'Signal'.repeat(20);
  for (const [title, frequency] of [['Demo FM candidate', 101e6], [longTitle, 101.05e6], ['Demo beacon', 101.1e6]]) {
    const response = await request.post('/api/bookmarks', {data: {
      frequency_hz: frequency, bandwidth_hz: 100e3, tag: title === longTitle ? 'Demo'.repeat(16) : 'Demo',
      title, modulation: 'Unknown', notes: 'Simulated data — UI demonstration only',
    }});
    expect(response.status()).toBe(201);
    ownedIds.add((await response.json()).id);
  }
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto('/');
  await page.getByRole('button', {name: 'Bookmarks', exact: true}).click();
  await expect(page.locator('.bookmark-flag')).toHaveCount(3);
  const panel = page.getByRole('complementary', {name: 'Spectrum bookmarks'});
  const table = panel.getByRole('table', {name: 'Saved signal bookmarks'});
  await expect(table.getByRole('row')).toHaveCount(4);
  await expectAlignedFlags(page);
  const expectControlsInPanel = async () => {
    await expect.poll(() => panel.evaluate(element => {
      const left = element.getBoundingClientRect().left + element.clientLeft;
      const right = left + element.clientWidth;
      const buttons = [...element.querySelectorAll('tbody button')];
      return element.scrollWidth === element.clientWidth && buttons.every(button => {
        const bounds = button.getBoundingClientRect();
        return bounds.left >= left && bounds.right <= right;
      });
    })).toBe(true);
  };
  const expectCompactRows = async () => {
    const heights = await table.locator('.bookmark-row').evaluateAll(rows => rows.map(row => row.getBoundingClientRect().height));
    expect(heights).toHaveLength(3);
    expect(Math.max(...heights)).toBeLessThanOrEqual(34);
  };
  await expectControlsInPanel();
  await expectCompactRows();
  await page.screenshot({path: 'test-results/bookmarks-desktop.png', fullPage: true});
  await page.setViewportSize({width: 390, height: 844});
  await expectAlignedFlags(page);
  await expectControlsInPanel();
  await page.screenshot({path: 'test-results/bookmarks-mobile.png', fullPage: true});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  const boxes = await page.locator('.bookmark-flag').evaluateAll(elements => elements.map(element => {
    const {left, right, top, bottom} = element.getBoundingClientRect();
    return {left, right, top, bottom};
  }));
  for (const [index, first] of boxes.entries()) {
    for (const second of boxes.slice(index + 1)) {
      expect(first.right <= second.left || second.right <= first.left || first.bottom <= second.top || second.bottom <= first.top).toBe(true);
    }
  }
  await page.setViewportSize({width: 320, height: 700});
  await expectControlsInPanel();
  await expectCompactRows();
  expect(await panel.evaluate(element => element.scrollHeight === element.clientHeight)).toBe(true);
  const details = table.getByRole('button', {name: 'Notes and details for ' + longTitle, exact: true});
  await details.click();
  await expect(table.getByText('Demo'.repeat(16), {exact: true})).toBeVisible();
  await expectControlsInPanel();
  await details.click();
  await table.getByRole('button', {name: '+ Channel from ' + longTitle, exact: true}).click({trial: true});
  await table.getByRole('button', {name: 'Delete ' + longTitle, exact: true}).click();
  await expectControlsInPanel();
  await table.getByRole('button', {name: 'Keep bookmark', exact: true}).click();
  await table.getByRole('button', {name: '+ Channel from ' + longTitle, exact: true}).click();
  const named = page.getByRole('tab', {name: longTitle + ' · 101.05 MHz', exact: true});
  await expect(named).toHaveAttribute('aria-selected', 'true');
  const close = page.getByRole('button', {name: 'Stop and close ' + longTitle + ' · 101.05 MHz', exact: true});
  await expect(close).toBeVisible();
  const closeBounds = await close.boundingBox();
  expect(closeBounds.x + closeBounds.width).toBeLessThanOrEqual(320);
  expect(await named.evaluate(tab => {
    const frequency = tab.querySelector('.channel-tab-frequency').getBoundingClientRect();
    return frequency.right <= tab.getBoundingClientRect().right && frequency.right <= innerWidth;
  })).toBe(true);
});

async function addBookmark(request, fields) {
  const response = await request.post('/api/bookmarks', {data: fields});
  expect(response.status()).toBe(201);
  const bookmark = await response.json();
  ownedIds.add(bookmark.id);
  return '/api/bookmarks/' + bookmark.id + '/tune';
}

async function listenState(request) {
  return (await request.get('/api/listen')).json();
}

async function focusReceiver(request, range) {
  expect((await request.post('/api/focus', {data: range})).ok()).toBe(true);
  await expect.poll(async () => (await listenState(request)).capture?.focus).toEqual(range);
}

test('a bookmark can add a new passband alongside receiving and dormant channels', async ({page, request}) => {
  await focusReceiver(request, [434.5e6, 435.5e6]);
  expect((await request.post('/api/listen/channels', {data: {mode: 'am', frequency_hz: 435e6}})).ok()).toBe(true);
  await focusReceiver(request, [144.8e6, 145.2e6]);
  expect((await request.post('/api/listen', {data: {mode: 'am', frequency_hz: 145e6, filter_hz: 10e3}})).ok()).toBe(true);
  const wide = 'Wide AM bookmark';
  const nearby = 'Nearby AM bookmark';
  await addBookmark(request, {title: wide, modulation: 'AM', frequency_hz: 145e6, bandwidth_hz: 20e3});
  await addBookmark(request, {title: nearby, modulation: 'AM', frequency_hz: 146e6, bandwidth_hz: 10e3});

  await page.goto('/');
  await page.getByRole('tab', {name: 'Bookmarks'}).click();
  await page.getByRole('button', {name: '+ Channel from ' + wide, exact: true}).click();
  const wideName = wide + ' · 145 MHz';
  await expect(page.getByRole('tabpanel', {name: wideName}).getByLabel('Filter (kHz)')).toHaveValue('20');
  expect((await listenState(request)).settings.filter_hz).toBe(10e3);

  await page.getByRole('tab', {name: 'Bookmarks'}).click();
  await page.getByRole('button', {name: '+ Channel from ' + nearby, exact: true}).click();
  await expect(page.getByRole('tab', {name: nearby + ' · 146 MHz'})).toHaveAttribute('aria-selected', 'true');
  const state = await listenState(request);
  expect(state.channels.map(channel => channel.settings.frequency_hz)).toEqual([435e6, 145e6, 146e6]);
  expect(state.capture.window[0]).toBeLessThanOrEqual(144.99e6);
  expect(state.capture.window[1]).toBeGreaterThanOrEqual(146.005e6);
});

test('bookmark recall preserves grouped Orbit carriers and rejects conflicts before navigation', async ({page, request}) => {
  const range = [154.5e6, 155.2e6];
  await focusReceiver(request, range);
  const orbit = (frequency_hz, filter_hz = 12500) => ({mode: 'vhf_qpsk', frequency_hz, filter_hz});
  const primary = orbit(154782300);
  const grouped = orbit(154907300);
  const extra = orbit(155032300);
  const title = 'Grouped Orbit carrier';
  const sameTune = await addBookmark(request, {title: 'Current Orbit tune', modulation: 'vhf_qpsk', frequency_hz: primary.frequency_hz});
  const groupedTune = await addBookmark(request, {title, modulation: 'vhf_qpsk', frequency_hz: grouped.frequency_hz});
  const extraTune = await addBookmark(request, {title: 'Other Orbit tab', modulation: 'vhf_qpsk', frequency_hz: extra.frequency_hz});
  const option = {data: {settings: primary, additional_channels: [grouped], revision: (await listenState(request)).revision}};
  expect((await request.post('/api/listen', option)).ok()).toBe(true);
  expect((await request.post('/api/listen/channels', {data: extra})).ok()).toBe(true);
  const initial = await listenState(request);
  expect((await request.post('/api/listen/orbit-capture', {
    data: {action: 'start', revision: initial.revision, orbit_generation: initial.orbit_generation},
  })).ok()).toBe(true);

  const same = await request.post(sameTune, {data: {span_hz: 600e3}});
  expect(same.status()).toBe(200);
  const recalled = await same.json();
  expect(recalled.listen).toMatchObject({revision: initial.revision, additional_channels: [grouped],
    orbit_capture: {status: 'recording'}});
  for (const path of [groupedTune, extraTune]) {
    expect((await request.post(path, {data: {span_hz: 300e3}})).status()).toBe(409);
  }
  const after = await (await request.get('/api/sweep')).json();
  expect(after).toMatchObject({focus: recalled.focus, navigation_revision: recalled.navigation_revision,
    bookmark_channel: primary, listen: {revision: initial.revision, additional_channels: [grouped], orbit_capture: {status: 'recording'}}});

  await page.goto('/');
  await page.getByRole('tab', {name: 'Bookmarks'}).click();
  await page.getByRole('button', {name: '+ Channel from ' + title, exact: true}).click();
  await expect(page.getByText(/already configured as an additional carrier on the primary Orbit channel/)).toBeVisible();
  expect((await listenState(request)).channels).toHaveLength(1);
});
