/*
 * Spare Parts: edit / delete of Stock In & Stock Out from the history page,
 * and the persistent "Other" custom unit. Run against a server seeded by
 * scripts/_spare_parts_browser_seed.py (see that file), at 375x812 (default)
 * and 1280x900 via --project/viewport override.
 */
const { test, expect } = require('@playwright/test');

async function login(page) {
  const res = await page.request.post('/api/login', {
    data: { username: 'sp-mgr', password: 'BrowserPass123', section: 'spare_parts' },
  });
  expect(res.ok(), await res.text()).toBeTruthy();
}

async function noHorizontalOverflow(page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(overflow).toBeLessThanOrEqual(0);
}

async function stockOf(page, name) {
  const parts = await (await page.request.get('/api/spare-parts')).json();
  return Number(parts.find(p => p.name === name).current_stock);
}

test('edit a historical Stock In, then delete a Stock Out, from history', async ({ page }) => {
  await login(page);
  await page.goto('/spare-parts-history.html');
  await page.locator('.date-group-head', { hasText: '2026-12-01' }).click();
  await noHorizontalOverflow(page);
  const row = page.locator('.movement-row', { hasText: 'STOCK_IN' }).filter({ hasText: '100' });
  await expect(row.getByRole('link', { name: 'Edit' })).toBeVisible();
  await expect(row.getByRole('button', { name: 'Delete' })).toBeVisible();

  await row.getByRole('link', { name: 'Edit' }).click();
  await expect(page.locator('#pageTitle')).toContainText('Edit Stock In');
  await expect(page.locator('#qtyInput')).toHaveValue('100');
  await expect(page.locator('#spareInput')).toHaveValue(/Browser Bearing/);
  await noHorizontalOverflow(page);
  await page.fill('#qtyInput', '80');
  await page.click('#submitBtn');
  await page.waitForURL(/spare-parts-history\.html#movement-/);
  await expect(page.locator('#sparePartsNotifications')).toContainText('updated successfully');
  await expect(page.locator('.movement-row.flash')).toContainText('80');
  expect(await stockOf(page, 'Browser Bearing')).toBe(110);

  // Delete the Stock Out (confirmation dialog), stay on the history page.
  await page.locator('.date-group-head', { hasText: '2026-12-02' }).click();
  page.once('dialog', d => {
    expect(d.message()).toContain('Delete this Stock Out record?');
    expect(d.message()).toContain("recalculate the product's stock balance");
    d.accept();
  });
  await page.locator('.movement-row', { hasText: 'STOCK_OUT' }).getByRole('button', { name: 'Delete' }).click();
  await expect(page.locator('#sparePartsNotifications')).toContainText('deleted successfully');
  await expect.poll(() => stockOf(page, 'Browser Bearing')).toBe(130);
  expect(page.url()).toContain('spare-parts-history.html');
  await noHorizontalOverflow(page);
});

test('invalid historical edit shows the clear message and changes nothing', async ({ page }) => {
  await login(page);
  const depts = await (await page.request.get('/api/spare-parts/departments')).json();
  const parts = await (await page.request.get('/api/spare-parts')).json();
  const part = parts.find(p => p.name === 'Browser Bearing');
  const total = Number(part.current_stock);
  // Issue ALL stock, so shrinking the earlier Stock In would make stock negative.
  const out = await page.request.post('/api/spare-parts/movements/stock-out', { data: {
    spare_part_id: part.id, quantity: String(total), requested_by: 'Sam', department_id: depts[0].id, date: '2026-12-04',
  }});
  expect(out.status()).toBe(201);
  const outId = (await out.json()).id;

  await page.goto('/spare-parts-history.html');
  await page.locator('.date-group-head', { hasText: '2026-12-01' }).click();
  await page.locator('.movement-row', { hasText: 'STOCK_IN' }).getByRole('link', { name: 'Edit' }).first().click();
  await expect(page.locator('#qtyInput')).toHaveValue(/^(100|80)$/);
  await page.fill('#qtyInput', '1');
  await page.click('#submitBtn');
  await expect(page.locator('#msg')).toContainText('would make available stock negative');
  expect(page.url()).toContain('?edit=');
  expect(await stockOf(page, 'Browser Bearing')).toBe(0);

  expect((await page.request.delete('/api/spare-parts/movements/' + outId)).ok()).toBeTruthy();
  expect(await stockOf(page, 'Browser Bearing')).toBe(total);
});

test('Other reveals New Unit Name and the saved unit appears in later dropdowns', async ({ page }) => {
  await login(page);
  const s = await (await page.request.get('/api/session')).json();
  expect(s.authed).toBeTruthy();
  await page.goto('/spare-parts-master.html');
  await expect(page.locator('#spUnitCustomWrap')).toBeHidden();
  await page.selectOption('#spUnit', '__other__');
  await expect(page.locator('#spUnitCustomWrap')).toBeVisible();
  await noHorizontalOverflow(page);
  await page.fill('#spName', 'Unit Test Item');
  await page.click('#createSpareBtn');
  await expect(page.locator('#spareMsg')).toContainText('Enter a unit name.');
  await page.fill('#spUnitCustom', '  Drums ');
  await page.click('#createSpareBtn');
  await expect(page.locator('#spareMsg')).toContainText('created successfully');
  await page.reload();
  await expect(page.locator('#spUnit option', { hasText: 'Drums' })).toHaveCount(1);
  const options = await page.locator('#spUnit option').allTextContents();
  expect(options.filter(o => o.toLowerCase() === 'drums').length).toBe(1);
  await page.selectOption('#spUnit', 'pcs');
  await expect(page.locator('#spUnitCustomWrap')).toBeHidden();
});
