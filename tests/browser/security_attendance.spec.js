/*
 * Security → Attendance. Run against a server seeded by
 * scripts/_security_browser_seed.py, at 375x812 (default) and 1280x900.
 * The spec drives the real import screen with synthetic device files.
 */
const { test, expect } = require('@playwright/test');

function userDat(users) {
  const bufs = users.map(([id, name], i) => {
    const rec = Buffer.alloc(72);
    rec.writeUInt16LE(i + 1, 0);
    rec.write(name, 11, 'latin1');
    rec[39] = 1;
    rec.write(String(id), 48, 'latin1');
    return rec;
  });
  return Buffer.concat(bufs);
}
function attlog(rows) {
  return Buffer.from(rows.map(([u, ts, st]) => `${String(u).padStart(9, ' ')}\t${ts}\t1\t${st}\t15\t0\r\n`).join(''));
}

async function login(page, user, section) {
  const res = await page.request.post('/api/login', { data: { username: user, password: 'BrowserPass123', section } });
  expect(res.ok(), await res.text()).toBeTruthy();
}
async function noOverflow(page) {
  const o = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  expect(o).toBeLessThanOrEqual(0);
}

test('import, all-employees overview, one employee, everyone, print and exports', async ({ page }) => {
  await login(page, 'sec-mgr', 'security');
  await page.goto('/security.html');
  await expect(page.locator('.brand')).toHaveText('SECURITY');
  await noOverflow(page);

  await page.goto('/security.html#import');
  const pick = async () => {
    await page.setInputFiles('#userFile', { name: 'user(2).dat', mimeType: 'application/octet-stream', buffer: userDat([[20, 'William Chiro'], [21, 'Ann Example']]) });
    await page.setInputFiles('#attFiles', [{ name: 'CKO_attlog.dat', mimeType: 'application/octet-stream', buffer: attlog([
    [20, '2026-10-01 07:35:24', 0], [20, '2026-10-01 18:32:11', 1], [20, '2026-10-02 08:22:00', 0],
    [21, '2026-10-01 07:50:00', 0], [21, '2026-10-31 18:00:00', 1], [99, '2026-10-05 08:00:00', 0],
  ]) }]);
  };
  await pick();
  await page.click('#analyseBtn');
  await expect(page.locator('#importPreview')).toContainText('Import preview');
  await expect(page.locator('#importPreview')).toContainText('2026-10-01 to 2026-10-31');
  await expect(page.locator('#importPreview')).toContainText('99');
  await noOverflow(page);
  await page.click('#importBtn');
  await expect(page.locator('#flash')).toContainText('Imported 6 punches');

  // Re-importing the same files imports nothing new.
  await pick();
  await page.click('#analyseBtn');
  await page.click('#importBtn');
  await expect(page.locator('#flash')).toContainText('Imported 0 punches; 6 duplicates skipped');

  await page.goto('/security.html#reports');
  await expect(page.locator('#overview tbody tr')).toHaveCount(3); // William, Ann, unmatched 99
  await noOverflow(page);
  await page.fill('#empSearch', 'William');
  await expect(page.locator('#overview tbody tr')).toHaveCount(1);
  await page.fill('#empSearch', '20');
  await expect(page.locator('#overview tbody tr')).toContainText('William Chiro');
  await page.locator('#overview [data-view]').first().click();
  await expect(page.locator('.sr')).toHaveCount(1);
  await expect(page.locator('.sr .name')).toHaveText('William Chiro');
  await expect(page.locator('.sr .meta')).toContainText('User ID: 20');
  await expect(page.locator('.sr .sum')).toContainText('Days with records');
  await expect(page.locator('.sr td.arr .ot').first()).toHaveText('On time');
  await expect(page.locator('.sr td.arr .lt').first()).toHaveText('Late');
  await noOverflow(page);

  // Everyone: one report per employee, kept apart; print hides controls and breaks pages.
  await page.fill('#empSearch', '');
  await page.click('#everyoneBtn');
  await expect(page.locator('.sr')).toHaveCount(3);
  const names = await page.locator('.sr .name').allTextContents();
  expect(names).toEqual(['William Chiro', 'Ann Example', 'Unmatched ID 99']);
  await page.emulateMedia({ media: 'print' });
  await expect(page.locator('#identityBar')).toBeHidden();
  await expect(page.locator('.filters')).toBeHidden();
  await expect(page.locator('#exportBar')).toBeHidden();
  const breaks = await page.locator('.sr').evaluateAll(els => els.map(e => getComputedStyle(e).breakAfter));
  expect(breaks.slice(0, 2)).toEqual(['page', 'page']);
  await page.emulateMedia({ media: 'screen' });

  for (const [id, ext] of [['#exPdf', 'pdf'], ['#exXlsx', 'xlsx'], ['#exDocx', 'docx']]) {
    const [download] = await Promise.all([page.waitForEvent('download'), page.click(id)]);
    expect(download.suggestedFilename()).toMatch(new RegExp('\\.' + ext + '$'));
  }
});

test('mapping an unmatched ID and import history', async ({ page }) => {
  await login(page, 'sec-mgr', 'security');
  await page.goto('/security.html#employees');
  await expect(page.locator('#unmatchedBox')).toContainText('ID 99');
  await page.fill('[data-map-name="99"]', 'Mapped Person');
  await page.click('[data-map="99"]');
  await expect(page.locator('#empList')).toContainText('Mapped Person');
  await noOverflow(page);
  await page.goto('/security.html#history');
  await expect(page.locator('#historyList tbody tr')).toHaveCount(2);
  await noOverflow(page);
});

test('another section cannot reach Security', async ({ page }) => {
  await login(page, 'sec-sp-mgr', 'spare_parts');
  const res = await page.request.get('/api/security/attendance/summary');
  expect(res.status()).toBe(403);
  await page.goto('/security.html');
  await expect(page).not.toHaveURL(/security\.html/);
  expect(await page.content()).not.toContain('forbidden_section');
});

test('an operator WITHOUT a Security grant is denied everywhere, even with a forged section', async ({ page }) => {
  await login(page, 'sec-op-ungranted', 'finished_goods');
  for (const path of ['summary', 'overview?month=2026-10', 'report.pdf?month=2026-10', 'employees']) {
    const res = await page.request.get('/api/security/attendance/' + path);
    expect(res.status(), path).toBe(403);
    expect((await res.json()).error).toBe('forbidden_section');
  }
  const up = await page.request.post('/api/security/attendance/import', { multipart: { files: { name: 'a_attlog.dat', mimeType: 'application/octet-stream', buffer: attlog([[5, '2026-10-01 07:00:00', 0]]) } } });
  expect(up.status()).toBe(403);
  // Logging into Security itself is refused.
  const denied = await page.request.post('/api/login', { data: { username: 'sec-op-ungranted', password: 'BrowserPass123', section: 'security' } });
  expect(denied.status()).toBe(403);
  await page.goto('/security.html');
  await expect(page).not.toHaveURL(/security\.html/);
  expect(await page.content()).not.toContain('forbidden_section');
});

test('an operator WITH an explicit Security grant can use the section', async ({ page }) => {
  await login(page, 'sec-op-granted', 'security');
  await page.goto('/security.html');
  await expect(page.locator('.brand')).toHaveText('SECURITY');
  expect((await page.request.get('/api/security/attendance/summary')).status()).toBe(200);
  await noOverflow(page);
});
