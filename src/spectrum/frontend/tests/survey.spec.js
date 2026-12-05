import {expect, test} from '@playwright/test';

test.afterEach(async ({request}) => {
  await request.post('/api/listen', {data: {stop: 'full'}});
});

test('survey verifies RF and can save and open the demodulator', async ({page, request}) => {
  await page.goto('/');
  await page.getByRole('button', {name: 'Survey', exact: true}).click();
  const panel = page.getByRole('complementary', {name: 'Spectrum survey'});
  await panel.getByLabel('From (MHz)').fill('98');
  await panel.getByLabel('To (MHz)').fill('99');
  await panel.getByRole('button', {name: 'Start survey', exact: true}).click();
  await expect(panel.getByRole('status')).toContainText('Complete', {timeout: 20000});
  const verified = panel.locator('li').filter({hasText: /98\.(?:599\d+|600\d*) MHz · Verified RF/});
  await verified.locator('summary').click();
  await expect(verified.getByText('FM stereo · RDS CAFE')).toBeVisible();
  await verified.getByRole('button', {name: 'Save bookmark'}).click();
  const open = verified.getByRole('button', {name: 'Open channel'});
  await expect(open).toBeEnabled();
  const response = await request.get('/api/bookmarks');
  const {bookmarks} = await response.json();
  expect(bookmarks.some(bookmark => bookmark.modulation === 'wfm_stereo' && bookmark.notes.includes('RDS PI CAFE'))).toBe(true);
  await open.click();
  await expect(page.getByRole('tab', {name: 'Channel', exact: true})).toHaveAttribute('aria-selected', 'true');
});
