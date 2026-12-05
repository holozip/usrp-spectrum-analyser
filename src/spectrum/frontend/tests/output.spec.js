import {expect, test} from '@playwright/test';

test('Output shows a possible alphanumeric reading beneath its numeric pager message', async ({page}) => {
  const original = '1399]865U61 2602169--364388]5]93-14-20913- 6.795]0.13.U 3]53';
  const alternate = '12:45-01 Bench test - Filter check';
  const sample = {id: 1, received_at: new Date().toISOString(), frequency_hz: 153350000, address: 12344,
    protocol: 'POCSAG', baud: 2400, kind: 'numeric', function: 0};
  await page.route('**/api/listen/paging', route => route.fulfill({json: {messages: [
    {...sample, text: original},
    {...sample, id: 2, address: 12345, text: '01234 56789 01234 56789  '},
    {...sample, id: 3, address: 12346, text: '1UU9]465U61 6602.1]262300'},
  ]}}));

  await page.goto('/');
  await page.getByRole('button', {name: 'Output', exact: true}).click();
  const output = page.getByRole('region', {name: 'Output', exact: true});
  const reader = output.getByRole('region', {name: 'Reading pane'});
  await output.getByRole('button', {name: /Capcode 12344/}).click();
  await expect(reader.getByText(original, {exact: true})).toBeVisible();
  await expect(reader.getByRole('heading', {name: 'Possible alphanumeric reading'})).toBeVisible();
  await expect(reader.getByText(alternate, {exact: true})).toBeVisible();
  await expect(reader.getByText('Numeric', {exact: true})).toBeVisible();

  await output.getByRole('searchbox', {name: 'Search output'}).fill('filter check');
  await expect(output.getByRole('listitem')).toHaveCount(1);
  await output.getByRole('searchbox', {name: 'Search output'}).clear();
  await output.getByRole('button', {name: /Capcode 12345/}).click();
  await expect(reader.getByRole('heading', {name: 'Capcode 12345'})).toBeVisible();
  await expect(reader.getByRole('heading', {name: 'Possible alphanumeric reading'})).toHaveCount(0);

  await output.getByRole('button', {name: /Capcode 12346/}).click();
  await expect(reader.getByRole('heading', {name: 'Possible alphanumeric reading'})).toBeVisible();
  await expect(reader.getByText('17:25-03 4812', {exact: true})).toBeVisible();
});

test('Output searches across receiver modes and holds the selected item when updates are paused', async ({page}) => {
  const now = Date.now();
  const at = offset => new Date(now + offset).toISOString();
  const pager = [{id: 1, received_at: at(-30_000), frequency_hz: 153350000, address: 12344,
    protocol: 'POCSAG', baud: 1200, kind: 'alpha', text: 'Runway lamp test\nMaintenance complete'}];
  const acars = [{id: 1, received_at: at(-7_200_000), frequency_hz: 131825000, aircraft: 'N123AB',
    label: 'Q0', text: 'Runway radio test'}];
  const clip = {id: 'sample', sequence: 1, started_at: at(-15_000), ended_at: at(-13_000),
    channel_hz: 125005000, frequency_hz: 125000000, duration_seconds: 2, transcript_status: 'pending'};
  const timeline = {archive_id: 'output-test', revision: 1, cleared_revision: 0, transmissions: [clip]};
  await page.route('**/api/sweep', async route => {
    const response = await route.fetch();
    const metadata = await response.json();
    metadata.listen.paging_revision = pager.length;
    metadata.listen.acars_revision = acars.length;
    metadata.band_monitor = {...metadata.band_monitor, archive_id: timeline.archive_id, revision: timeline.revision};
    await route.fulfill({response, json: metadata});
  });
  await page.route('**/api/listen/paging', route => route.fulfill({json: {messages: pager}}));
  await page.route('**/api/listen/acars', route => route.fulfill({json: {messages: acars}}));
  await page.route('**/api/band-monitor', route => route.fulfill({json: timeline}));

  await page.setViewportSize({width: 1280, height: 800});
  await page.goto('/');
  await page.getByRole('button', {name: 'Output', exact: true}).click();
  const output = page.getByRole('region', {name: 'Output', exact: true});
  const results = output.getByRole('region', {name: 'Output results'});
  const reader = output.getByRole('region', {name: 'Reading pane'});
  const spectrum = page.getByRole('region', {name: 'Spectrum plot'});
  const search = output.getByRole('searchbox', {name: 'Search output'});
  const tabs = page.getByRole('tablist', {name: 'Receiver panels'});
  const outputTab = tabs.getByRole('tab', {name: 'Output'});
  const rows = results.getByRole('listitem');
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toContainText('Channel 125.005');
  await expect(outputTab).toBeFocused();
  await expect(spectrum).toBeInViewport();
  const desktopSpectrum = await spectrum.boundingBox();
  expect((await output.boundingBox()).x).toBeGreaterThan(desktopSpectrum.x + desktopSpectrum.width);
  const freeze = spectrum.getByRole('button', {name: 'Freeze trace'});
  await freeze.click();
  await expect(freeze).toHaveAttribute('aria-pressed', 'true');
  await expect(output).toBeVisible();
  await freeze.click();
  expect((await rows.first().boundingBox()).height).toBeLessThan(32);
  await rows.first().getByRole('button').press('Enter');
  await expect(reader).toBeFocused();
  await expect(reader.getByText('Transcribing…')).toBeVisible();
  await output.getByRole('button', {name: 'Pause updates'}).click();
  await outputTab.press('ArrowRight');
  const channelTab = tabs.getByRole('tab', {name: 'Channel'});
  await expect(channelTab).toHaveAttribute('aria-selected', 'true');
  await expect(channelTab).toBeFocused();
  await expect(output).toBeHidden();
  await channelTab.press('Home');
  await expect(outputTab).toBeFocused();
  await expect(tabs.getByRole('tab')).toHaveText(['Output', 'Channel', 'Bookmarks', 'Survey']);
  await expect(output.getByRole('status')).toHaveText('Paused');

  clip.transcript = 'Runway inspection complete.';
  clip.transcript_status = 'ready';
  timeline.revision++;
  pager.unshift({...pager[0], id: 2, received_at: at(-1000), protocol: 'FLEX', text: 'New systems check'});
  pager.unshift({...pager[0], id: 3, received_at: at(-500), kind: 'tone_only', text: ''});
  await expect(reader.getByText(clip.transcript, {exact: true})).toBeVisible();
  const newItems = output.getByRole('button', {name: 'Show 1 new item'});
  await expect(newItems).toBeVisible();
  await expect(rows).toHaveCount(3);
  await newItems.click();
  await expect(rows).toHaveCount(4);
  await expect(rows.first()).toContainText('New systems check');
  await expect(reader.getByRole('heading', {name: 'Channel 125.005'})).toBeVisible();

  await search.fill('runway');
  await expect(rows).toHaveCount(3);
  await output.getByLabel('Time range').selectOption('60');
  await expect(rows).toHaveCount(2);
  await output.getByRole('button', {name: 'Pager', exact: true}).click();
  await expect(rows).toHaveCount(1);
  await search.clear();
  await output.getByLabel('Protocol', {exact: true}).selectOption('FLEX');
  await expect(reader.getByText('New systems check', {exact: true})).toBeVisible();

  await output.getByRole('button', {name: 'Close output'}).click();
  await expect(output).toBeHidden();
  await expect(spectrum).toBeInViewport();
  await expect(page.getByRole('button', {name: 'Output', exact: true})).toBeFocused();
  await page.getByRole('button', {name: 'Output', exact: true}).click();
  await expect(output.getByLabel('Protocol', {exact: true})).toHaveValue('FLEX');
  await expect(output.getByLabel('Time range')).toHaveValue('60');
  await expect(rows).toHaveCount(1);
  await page.setViewportSize({width: 390, height: 800});
  const spectrumBounds = await spectrum.boundingBox();
  expect((await output.boundingBox()).y).toBeGreaterThan(spectrumBounds.y + spectrumBounds.height);
  const autoRange = await spectrum.getByRole('button', {name: 'Auto range'}).boundingBox();
  expect(autoRange.x + autoRange.width).toBeLessThan(spectrumBounds.x + spectrumBounds.width);
  await expect(page.getByRole('separator', {name: 'Side panel width'})).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await page.unrouteAll({behavior: 'wait'});
});

test('side panel width can be dragged and adjusted with the keyboard, and survives reload', async ({page}) => {
  await page.setViewportSize({width: 1280, height: 800});
  await page.goto('/');
  const open = page.getByRole('button', {name: 'Output', exact: true});
  await open.click();
  const divider = page.getByRole('separator', {name: 'Side panel width'});
  const width = async () => Number(await divider.getAttribute('aria-valuenow'));
  await expect(divider).toHaveAttribute('aria-valuenow', /\d+/);
  const initial = await width();
  const {x, y, height} = await divider.boundingBox();
  await page.mouse.move(x + 4, y + height / 2);
  await page.mouse.down();
  await page.mouse.move(x + 4 - 75, y + height / 2, {steps: 4});
  await page.mouse.up();
  await expect.poll(width).toBe(initial + 75);
  await divider.press('ArrowRight');
  await expect.poll(width).toBe(initial + 59);
  await page.getByRole('tab', {name: 'Bookmarks'}).click();
  await expect.poll(width).toBe(initial + 59);
  await page.getByRole('button', {name: 'Add bookmark'}).click();
  const title = page.getByRole('textbox', {name: 'Title', exact: true});
  await title.fill('Draft to keep');
  await page.getByRole('tab', {name: 'Output'}).click();
  await expect(title).toBeHidden();
  await page.getByRole('tab', {name: 'Bookmarks'}).click();
  await expect(title).toHaveValue('Draft to keep');
  await page.reload();
  await open.click();
  await expect.poll(width).toBe(initial + 59);
  await divider.press('Home');
  await expect(divider).toHaveAttribute('aria-valuenow', await divider.getAttribute('aria-valuemin'));
});
