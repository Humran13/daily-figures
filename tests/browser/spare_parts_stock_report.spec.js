/*
 * Spare Parts dashboard → filtered inventory → Print / Export PDF.
 * Run against a server seeded by scripts/_stock_report_browser_seed.py at
 * 375x812 (default) and 1280x900.
 */
const { test, expect } = require('@playwright/test');

async function login(page) {
  const res = await page.request.post('/api/login', { data: { username: 'sr-mgr', password: 'BrowserPass123', section: 'spare_parts' } });
  expect(res.ok(), await res.text()).toBeTruthy();
}
async function noOverflow(page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
}
async function capturePrint(page) {
  await page.evaluate(() => { window.__printed = 0; window.print = () => { window.__printed++; }; });
}
async function printedRows(page) {
  return page.locator('#stockPrintReport .pr-table tbody tr td:first-child').allInnerTexts();
}

test('Low Stock: page, Print and PDF show the same filtered items', async ({ page }) => {
  await login(page);
  await page.goto('/spare-parts.html?stock=low#inventory');
  await expect(page.locator('#inventoryList')).toContainText('Bearing Alpha');
  await expect(page.locator('#inventoryList .inventory-row')).toHaveCount(2);
  await expect(page.locator('#printInventoryBtn')).toBeVisible();
  await expect(page.locator('#exportInventoryPdfBtn')).toBeVisible();
  await noOverflow(page);
  await capturePrint(page);

  await page.click('#printInventoryBtn');
  await expect.poll(() => page.evaluate(() => window.__printed)).toBe(1);
  expect((await printedRows(page)).sort()).toEqual(['Bearing Alpha', 'Fuse Delta']);
  await expect(page.locator('#stockPrintReport .pr-sub')).toHaveText('LOW STOCK');
  await expect(page.locator('#stockPrintReport')).toContainText('Total filtered items');
  await expect(page.locator('#stockPrintReport')).not.toContainText('Bearing Beta');
  // Print media shows only the report.
  await page.emulateMedia({ media: 'print' });
  await expect(page.locator('#stockPrintReport')).toBeVisible();
  await expect(page.locator('#appShell')).toBeHidden();
  await page.emulateMedia({ media: 'screen' });

  const [download] = await Promise.all([page.waitForEvent('download'), page.click('#exportInventoryPdfBtn')]);
  expect(download.suggestedFilename()).toBe('spare-parts-low-stock.pdf');
  const buf = require('fs').readFileSync(await download.path());
  expect(buf.slice(0, 5).toString()).toBe('%PDF-');
  await noOverflow(page);
});

test('No Stock: Print and PDF; search + category stay applied', async ({ page }) => {
  await login(page);
  await page.goto('/spare-parts.html?stock=no_stock#inventory');
  await expect(page.locator('#inventoryList .inventory-row')).toHaveCount(2);
  await capturePrint(page);
  await page.click('#printInventoryBtn');
  await expect.poll(() => page.evaluate(() => window.__printed)).toBe(1);
  expect((await printedRows(page)).sort()).toEqual(['Bearing Beta', 'Relay Gamma']);
  await expect(page.locator('#stockPrintReport .pr-sub')).toHaveText('NO STOCK');

  // Search "Bearing" narrows both the page and the report.
  await page.fill('#inventorySearch', 'Bearing');
  await expect(page.locator('#inventoryList .inventory-row')).toHaveCount(1);
  await page.click('#printInventoryBtn');
  await expect.poll(() => page.evaluate(() => window.__printed)).toBe(2);
  expect(await printedRows(page)).toEqual(['Bearing Beta']);
  await expect(page.locator('#stockPrintReport')).toContainText('Search: Bearing');
  const [d1] = await Promise.all([page.waitForEvent('download'), page.click('#exportInventoryPdfBtn')]);
  expect(d1.suggestedFilename()).toBe('spare-parts-no-stock.pdf');

  // Category Electrical + search cleared → only Relay Gamma.
  await page.fill('#inventorySearch', '');
  await page.selectOption('#inventoryCategoryFilter', { label: 'Electrical' });
  await expect(page.locator('#inventoryList .inventory-row')).toHaveCount(1);
  await page.click('#printInventoryBtn');
  await expect.poll(() => page.evaluate(() => window.__printed)).toBe(3);
  expect(await printedRows(page)).toEqual(['Relay Gamma']);
  await expect(page.locator('#stockPrintReport')).toContainText('Category: Electrical');
  await noOverflow(page);
});

test('zero results: nothing is printed or downloaded', async ({ page }) => {
  await login(page);
  await page.goto('/spare-parts.html?stock=low#inventory');
  await expect(page.locator('#inventoryList .inventory-row')).toHaveCount(2);
  await capturePrint(page);
  await page.fill('#inventorySearch', 'zzznothing');
  await expect(page.locator('#inventoryList')).toContainText('No matching spare parts');
  await page.click('#printInventoryBtn');
  await expect(page.locator('body')).toContainText('No inventory items match the selected filters.');
  expect(await page.evaluate(() => window.__printed)).toBe(0);
  let downloaded = false;
  page.on('download', () => { downloaded = true; });
  await page.click('#exportInventoryPdfBtn');
  await expect(page.locator('body')).toContainText('No inventory items match the selected filters.');
  expect(downloaded).toBe(false);
});
