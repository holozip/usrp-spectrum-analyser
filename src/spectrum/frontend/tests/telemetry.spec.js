import {expect, test} from '@playwright/test';

test('Telemetry mode shows CRC-verified packet details in Output', async ({page, request}) => {
  const frequency = 153100000;
  const focus = [152700000, 153500000];
  const raw = '50 08 00 12 34 05 00 12 34 97 60 2E';
  const packet = {id: 1, received_at: new Date().toISOString(), frequency_hz: frequency,
    transmitter_id: 0x001234, pulse_count: 4660, raw_hex: raw};
  const packets = [];
  await page.route('**/api/sweep', async route => {
    const response = await route.fetch();
    const metadata = await response.json();
    metadata.listen.telemetry_revision = packets.length;
    await route.fulfill({response, json: metadata});
  });
  await page.route('**/api/listen/telemetry', route => route.fulfill({json: {messages: packets}}));

  expect((await request.post('/api/focus', {data: focus})).ok()).toBe(true);
  await page.goto('/');
  await page.getByRole('button', {name: 'Channel', exact: true}).click();
  const channel = page.getByRole('complementary', {name: 'Channel controls'});
  await channel.getByLabel('Frequency (MHz)').fill('153.100');
  await channel.getByLabel('Demodulator').selectOption('telemetry');
  await expect(channel.getByLabel('Filter (kHz)')).toHaveValue('20');
  try {
    await channel.getByRole('button', {name: 'Start telemetry decoding'}).click();
    await expect(channel.getByRole('status')).toHaveText('Decoding telemetry');
    expect(await (await request.get('/api/listen/telemetry')).json()).toEqual({messages: []});
    await channel.getByRole('button', {name: 'Open telemetry output'}).click();
    const output = page.locator('#output-tabpanel');
    await expect(output.getByRole('heading', {name: 'Output', exact: true})).toBeVisible();
    await expect(output.getByText('Waiting for telemetry packets…')).toBeVisible();
    packets.push(packet);
    await expect(output.getByRole('heading', {name: 'Transmitter ID 0x001234'})).toBeVisible();
    await expect(output.getByText('Likely pulse count', {exact: true})).toBeVisible();
    await expect(output.getByText(packet.pulse_count.toLocaleString(), {exact: true})).toBeVisible();
    await expect(output.getByText('CRC-16/MODBUS verified')).toBeVisible();
    await expect(output.getByText(raw)).toBeVisible();
  } finally {
    await request.post('/api/listen', {data: {stop: 'full'}});
  }
});
